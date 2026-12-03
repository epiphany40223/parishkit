-- Frozen copy (#205): the retired rehearsal credential tables, their keys,
-- indexes and triggers, the trigger functions only they used, and each
-- function and check migration 0215 replaces, as they were before it
-- (generated from the migrated database at 0212). For test_users_swap's
-- swap_pending and test_testing_credentials.
-- Never edit it to follow a later change.

-- function stewardship_rehearsal_code_mac_retention_v1
CREATE OR REPLACE FUNCTION public.stewardship_rehearsal_code_mac_retention_v1()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$ BEGIN
    IF TG_OP='DELETE' AND EXISTS(SELECT 1 FROM stewardship_rehearsal_epoch
            WHERE id=OLD.epoch_id AND state='invalidated') THEN RETURN OLD; END IF;
    RAISE EXCEPTION 'Rehearsal MACs cannot change before invalidated cleanup'
        USING ERRCODE = '23514';
END $function$;

-- function stewardship_rehearsal_credential_mutable_v1
CREATE OR REPLACE FUNCTION public.stewardship_rehearsal_credential_mutable_v1()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
            BEGIN
                IF NEW."id" IS DISTINCT FROM OLD."id" OR NEW."created_at" IS DISTINCT FROM OLD."created_at" OR NEW."epoch_id" IS DISTINCT FROM OLD."epoch_id" OR NEW."family_id" IS DISTINCT FROM OLD."family_id" THEN
                    RAISE EXCEPTION 'Record identity and bindings are immutable'
                        USING ERRCODE = '23514';
                END IF;
                IF NEW.version IS DISTINCT FROM OLD.version + 1 THEN
                    RAISE EXCEPTION 'Every update must advance the record version'
                        USING ERRCODE = '23514';
                END IF;
                NEW.updated_at := statement_timestamp();
                RETURN NEW;
            END;
            $function$;

-- function stewardship_rehearsal_delete_v1
CREATE OR REPLACE FUNCTION public.stewardship_rehearsal_delete_v1()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$ BEGIN
    IF NOT EXISTS(SELECT 1 FROM stewardship_rehearsal_epoch
                  WHERE id=OLD.epoch_id AND state='invalidated') THEN
        RAISE EXCEPTION 'Rehearsal details require invalidation before cleanup'
            USING ERRCODE='23514';
    END IF;
    RETURN OLD;
END $function$;

-- function stewardship_rehearsal_reservation_immutable_v1
CREATE OR REPLACE FUNCTION public.stewardship_rehearsal_reservation_immutable_v1()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
            BEGIN
                RAISE EXCEPTION 'Historical records are append-only'
                    USING ERRCODE = '23514';
            END;
            $function$;

-- function stewardship_family_mail_reservation_v1
CREATE OR REPLACE FUNCTION public.stewardship_family_mail_reservation_v1()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
BEGIN
    -- Reservations deliberately have no retained Family/epoch/actor binding.
    -- The compiled credential owner computes the domain-separated MAC; SQL has
    -- no MAC/decryption key. Require its active task and an actually used key.
    -- Scheduled preparation and chosen-Family tests are the two credential
    -- owners; each proves the credential against its own live task and ticket.
    IF current_user='pk_stewardship_worker' AND NOT EXISTS (
        SELECT 1 FROM public.stewardship_rehearsal_credential credential
        JOIN public.stewardship_rehearsal_epoch epoch ON epoch.id=credential.epoch_id
        JOIN public.stewardship_task_run task ON task.id=credential.correlation_id
          AND task.state='running' AND task.task_type IN ('family_mail_prepare','family_mail_test')
          AND task.worker_id=credential.actor_id AND task.lease_expires_at>clock_timestamp()
        WHERE epoch.campaign_id=NEW.campaign_id
          AND EXISTS (SELECT 1 FROM public.stewardship_task_event claim
              WHERE claim.run_id=task.id AND claim.fence=task.fence
                AND claim.action='claim' AND credential.created_at>=claim.created_at)
          AND EXISTS (SELECT 1 FROM public.stewardship_rehearsal_code_mac fingerprint
              WHERE fingerprint.credential_id=credential.id AND fingerprint.key_id=NEW.key_id)
          AND ((task.task_type='family_mail_prepare' AND public.stewardship_family_mail_write_admitted_v1(
              'stewardship_rehearsal_credential',jsonb_build_object(
                  'family_id',credential.family_id,'epoch_id',credential.epoch_id,
                  'actor_id',credential.actor_id,'correlation_id',credential.correlation_id),NULL) IS TRUE)
            OR (task.task_type='family_mail_test' AND public.stewardship_family_test_write_admitted_v1(
              'stewardship_rehearsal_credential',jsonb_build_object(
                  'family_id',credential.family_id,'epoch_id',credential.epoch_id,
                  'actor_id',credential.actor_id,'correlation_id',credential.correlation_id)) IS TRUE))
    ) THEN
        RAISE EXCEPTION 'Rehearsal reservations require current preparation ownership'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $function$;

-- tables
CREATE TABLE public.stewardship_rehearsal_code_mac (
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT statement_timestamp() NOT NULL,
    actor_id uuid,
    correlation_id uuid NOT NULL,
    key_id character varying(48) NOT NULL,
    algorithm character varying(24) NOT NULL,
    digest character varying(64) NOT NULL,
    credential_id uuid NOT NULL,
    epoch_id uuid NOT NULL,
    CONSTRAINT rehearsal_code_mac_format CHECK ((((algorithm)::text = 'hmac-sha256-v1'::text) AND ((digest)::text ~ '^[0-9a-f]{64}$'::text)))
);

CREATE TABLE public.stewardship_rehearsal_credential (
    id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT statement_timestamp() NOT NULL,
    actor_id uuid,
    correlation_id uuid NOT NULL,
    updated_at timestamp with time zone DEFAULT statement_timestamp() NOT NULL,
    version bigint NOT NULL,
    code_ciphertext text NOT NULL,
    token_ciphertext text NOT NULL,
    token_digest character varying(64) NOT NULL,
    family_id uuid NOT NULL,
    epoch_id uuid NOT NULL,
    CONSTRAINT stewardship_campaigns_rehearsalcredential_positive_version CHECK ((version >= 1)),
    CONSTRAINT stewardship_rehearsal_credential_version_check CHECK ((version >= 0))
);

CREATE TABLE public.stewardship_rehearsal_reservation (
    id uuid NOT NULL,
    key_id character varying(48) NOT NULL,
    algorithm character varying(24) NOT NULL,
    digest character varying(64) NOT NULL,
    campaign_id uuid NOT NULL,
    CONSTRAINT rehearsal_reservation_format CHECK ((((algorithm)::text = 'hmac-sha256-v1'::text) AND ((digest)::text ~ '^[0-9a-f]{64}$'::text)))
);

ALTER TABLE ONLY public.stewardship_rehearsal_code_mac
    ADD CONSTRAINT rehearsal_code_key_once UNIQUE (credential_id, key_id);

ALTER TABLE ONLY public.stewardship_rehearsal_code_mac
    ADD CONSTRAINT rehearsal_epoch_code_key_unique UNIQUE (epoch_id, key_id, digest);

ALTER TABLE ONLY public.stewardship_rehearsal_credential
    ADD CONSTRAINT rehearsal_epoch_family_once UNIQUE (epoch_id, family_id);

ALTER TABLE ONLY public.stewardship_rehearsal_credential
    ADD CONSTRAINT rehearsal_epoch_token_unique UNIQUE (epoch_id, token_digest);

ALTER TABLE ONLY public.stewardship_rehearsal_reservation
    ADD CONSTRAINT rehearsal_reservation_unique UNIQUE (campaign_id, key_id, algorithm, digest);

ALTER TABLE ONLY public.stewardship_rehearsal_code_mac
    ADD CONSTRAINT stewardship_rehearsal_code_mac_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.stewardship_rehearsal_credential
    ADD CONSTRAINT stewardship_rehearsal_credential_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.stewardship_rehearsal_reservation
    ADD CONSTRAINT stewardship_rehearsal_reservation_pkey PRIMARY KEY (id);

CREATE INDEX stewardship_rehearsal_code_mac_correlation_id_f9eee84e ON public.stewardship_rehearsal_code_mac USING btree (correlation_id);

CREATE INDEX stewardship_rehearsal_code_mac_credential_id_e7b83882 ON public.stewardship_rehearsal_code_mac USING btree (credential_id);

CREATE INDEX stewardship_rehearsal_code_mac_epoch_id_883778c1 ON public.stewardship_rehearsal_code_mac USING btree (epoch_id);

CREATE INDEX stewardship_rehearsal_credential_correlation_id_7978dbdd ON public.stewardship_rehearsal_credential USING btree (correlation_id);

CREATE INDEX stewardship_rehearsal_credential_epoch_id_abc6bce4 ON public.stewardship_rehearsal_credential USING btree (epoch_id);

CREATE INDEX stewardship_rehearsal_credential_family_id_78761ef6 ON public.stewardship_rehearsal_credential USING btree (family_id);

CREATE INDEX stewardship_rehearsal_reservation_campaign_id_e7ce330f ON public.stewardship_rehearsal_reservation USING btree (campaign_id);

CREATE TRIGGER family_mail_credential_write BEFORE INSERT ON public.stewardship_rehearsal_credential FOR EACH ROW EXECUTE FUNCTION public.stewardship_family_mail_outbox_write_v1();

CREATE TRIGGER family_mail_fingerprint_write BEFORE INSERT ON public.stewardship_rehearsal_code_mac FOR EACH ROW EXECUTE FUNCTION public.stewardship_family_mail_outbox_write_v1();

CREATE TRIGGER family_mail_reservation_write BEFORE INSERT ON public.stewardship_rehearsal_reservation FOR EACH ROW EXECUTE FUNCTION public.stewardship_family_mail_reservation_v1();

CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_rehearsal_code_mac FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('rehearsal_macs');

CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_rehearsal_credential FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('rehearsal_credentials');

CREATE TRIGGER stewardship_credential_scope_v1 BEFORE INSERT OR UPDATE ON public.stewardship_rehearsal_code_mac FOR EACH ROW EXECUTE FUNCTION public.stewardship_credential_scope_v1();

CREATE TRIGGER stewardship_credential_scope_v1 BEFORE INSERT OR UPDATE ON public.stewardship_rehearsal_credential FOR EACH ROW EXECUTE FUNCTION public.stewardship_credential_scope_v1();

CREATE TRIGGER stewardship_rehearsal_code_mac_retention_guard_v1 BEFORE DELETE OR UPDATE ON public.stewardship_rehearsal_code_mac FOR EACH ROW EXECUTE FUNCTION public.stewardship_rehearsal_code_mac_retention_v1();

CREATE TRIGGER stewardship_rehearsal_credential_mutable_guard_v1 BEFORE UPDATE ON public.stewardship_rehearsal_credential FOR EACH ROW EXECUTE FUNCTION public.stewardship_rehearsal_credential_mutable_v1();

CREATE TRIGGER stewardship_rehearsal_delete_v1 BEFORE DELETE ON public.stewardship_rehearsal_code_mac FOR EACH ROW EXECUTE FUNCTION public.stewardship_rehearsal_delete_v1();

CREATE TRIGGER stewardship_rehearsal_delete_v1 BEFORE DELETE ON public.stewardship_rehearsal_credential FOR EACH ROW EXECUTE FUNCTION public.stewardship_rehearsal_delete_v1();

CREATE TRIGGER stewardship_rehearsal_reservation_immutable_guard_v1 BEFORE DELETE OR UPDATE ON public.stewardship_rehearsal_reservation FOR EACH ROW EXECUTE FUNCTION public.stewardship_rehearsal_reservation_immutable_v1();

ALTER TABLE ONLY public.stewardship_rehearsal_reservation
    ADD CONSTRAINT stewardship_rehearsa_campaign_id_e7ce330f_fk_stewardsh FOREIGN KEY (campaign_id) REFERENCES public.stewardship_campaign(id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY public.stewardship_rehearsal_code_mac
    ADD CONSTRAINT stewardship_rehearsa_credential_id_e7b83882_fk_stewardsh FOREIGN KEY (credential_id) REFERENCES public.stewardship_rehearsal_credential(id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY public.stewardship_rehearsal_code_mac
    ADD CONSTRAINT stewardship_rehearsa_epoch_id_883778c1_fk_stewardsh FOREIGN KEY (epoch_id) REFERENCES public.stewardship_rehearsal_epoch(id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY public.stewardship_rehearsal_credential
    ADD CONSTRAINT stewardship_rehearsa_epoch_id_abc6bce4_fk_stewardsh FOREIGN KEY (epoch_id) REFERENCES public.stewardship_rehearsal_epoch(id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY public.stewardship_rehearsal_credential
    ADD CONSTRAINT stewardship_rehearsa_family_id_78761ef6_fk_stewardsh FOREIGN KEY (family_id) REFERENCES public.stewardship_family_campaign(id) DEFERRABLE INITIALLY DEFERRED;

-- checks
ALTER TABLE public.stewardship_outbox_message DROP CONSTRAINT outbox_credential_namespace;
ALTER TABLE public.stewardship_outbox_message ADD CONSTRAINT outbox_credential_namespace CHECK ((((credential_epoch_id IS NULL) AND ((credential_namespace)::text = 'none'::text) AND (rehearsal_epoch_id IS NULL) AND (sealed_key_id IS NULL) AND (sealed_substitutions IS NULL) AND (token_generation_id IS NULL)) OR ((family_id IS NOT NULL) AND (((credential_epoch_id IS NOT NULL) AND ((credential_namespace)::text = 'production'::text) AND ((mode)::text = 'production'::text) AND (rehearsal_epoch_id IS NULL) AND (token_generation_id IS NOT NULL)) OR ((credential_epoch_id IS NULL) AND ((credential_namespace)::text = 'rehearsal'::text) AND ((mode)::text = 'testing'::text) AND (rehearsal_epoch_id IS NOT NULL) AND (token_generation_id IS NULL))))));
ALTER TABLE public.stewardship_outbox_message DROP CONSTRAINT outbox_family_test_testing;
ALTER TABLE public.stewardship_outbox_message ADD CONSTRAINT outbox_family_test_testing CHECK (((NOT ((purpose)::text = 'family_test'::text)) OR (((credential_namespace)::text = 'rehearsal'::text) AND ((mode)::text = 'testing'::text))));

-- function stewardship_family_login_v1
CREATE OR REPLACE FUNCTION public.stewardship_family_login_v1(session_key character varying, family_uuid uuid, correlation uuid, code_digests jsonb, link_token text)
 RETURNS uuid
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE
    runtime_row public.stewardship_system_configuration;
    campaign_row public.stewardship_campaign;
    config_row public.stewardship_campaign_configuration;
    credential_row public.stewardship_campaign_credentials;
    link_epoch uuid;
    testing boolean;
    epoch uuid;
    matched uuid[];
    link_digest text;
    instant timestamptz := statement_timestamp();
    session_uuid uuid := gen_random_uuid();
BEGIN
    -- Exactly one credential, for a fresh live Django session of this login.
    IF (code_digests IS NULL) = (link_token IS NULL) OR family_uuid IS NULL
       OR correlation IS NULL
       OR NOT EXISTS (SELECT 1 FROM public.django_session
                      WHERE django_session.session_key=stewardship_family_login_v1.session_key
                        AND expire_date>instant)
       OR EXISTS (SELECT 1 FROM public.stewardship_portal_session
                  WHERE session_id=stewardship_family_login_v1.session_key)
       OR EXISTS (SELECT 1 FROM public.stewardship_family_session
                  WHERE session_id=stewardship_family_login_v1.session_key) THEN
        RETURN NULL;
    END IF;
    -- The Python sign-in already holds these share locks; they keep source,
    -- restore, mode and credential writers out until the session commits.
    SELECT * INTO runtime_row FROM public.stewardship_system_configuration FOR SHARE;
    SELECT family_link_epoch INTO link_epoch FROM public.stewardship_credential_deployment FOR SHARE;
    SELECT * INTO campaign_row FROM public.stewardship_campaign WHERE id=runtime_row.current_campaign_id;
    SELECT * INTO config_row FROM public.stewardship_campaign_configuration
        WHERE id=campaign_row.active_configuration_id;
    SELECT * INTO credential_row FROM public.stewardship_campaign_credentials
        WHERE campaign_id=campaign_row.id FOR SHARE;
    testing := runtime_row.mode='testing';
    epoch := CASE WHEN testing THEN credential_row.rehearsal_epoch_id END;
    -- The same admission as accounts/family_authentication.py _scope and
    -- campaigns/lifecycle.py portal_admitted, checked at this statement.
    IF runtime_row.id IS NULL OR runtime_row.restore_review_required OR link_epoch IS NULL
       OR campaign_row.id IS NULL OR config_row.id IS NULL OR credential_row.id IS NULL
       OR credential_row.go_live_gate OR credential_row.population_dirty
       OR NOT (config_row.starts_at<=public.stewardship_campaign_now_v1()
               AND public.stewardship_campaign_now_v1()<config_row.ends_at)
       OR (testing AND (campaign_row.state<>'draft' OR NOT EXISTS (
            SELECT 1 FROM public.stewardship_rehearsal_epoch
            WHERE id=epoch AND campaign_id=campaign_row.id AND state='active')))
       OR (NOT testing AND campaign_row.state NOT IN ('scheduled','active'))
       OR NOT EXISTS (SELECT 1 FROM public.stewardship_family_campaign
                      WHERE id=family_uuid AND campaign_id=campaign_row.id AND portal_eligible) THEN
        RETURN NULL;
    END IF;
    IF code_digests IS NOT NULL THEN
        -- One MAC per accepted key, at most MAX_RING_KEYS (32,
        -- accounts/cryptography.py); the presented set must identify exactly
        -- this one eligible Family, as the Python lookup requires.
        IF jsonb_typeof(code_digests)<>'object'
           OR (SELECT count(*) FROM jsonb_object_keys(code_digests)) NOT BETWEEN 1 AND 32 THEN
            RETURN NULL;
        END IF;
        IF testing THEN
            SELECT array_agg(DISTINCT credential.family_id) INTO matched
            FROM jsonb_each_text(code_digests) presented
            JOIN public.stewardship_rehearsal_code_mac mac
                ON mac.key_id=presented.key AND mac.digest=presented.value AND mac.epoch_id=epoch
            JOIN public.stewardship_rehearsal_credential credential
                ON credential.id=mac.credential_id AND credential.epoch_id=epoch
            JOIN public.stewardship_family_campaign eligible
                ON eligible.id=credential.family_id AND eligible.portal_eligible;
        ELSE
            SELECT array_agg(DISTINCT mac.family_id) INTO matched
            FROM jsonb_each_text(code_digests) presented
            JOIN public.stewardship_family_code_mac mac
                ON mac.key_id=presented.key AND mac.digest=presented.value
                AND mac.campaign_id=campaign_row.id
            JOIN public.stewardship_family_campaign eligible
                ON eligible.id=mac.family_id AND eligible.portal_eligible;
        END IF;
        IF matched IS DISTINCT FROM ARRAY[family_uuid] THEN
            RETURN NULL;
        END IF;
    ELSE
        -- accounts/cryptography.py token_digest: SHA-256 over length-prefixed
        -- purpose, campaign, mode and the 32-byte token payload.
        IF link_token !~ '^(test\.)?[A-Za-z0-9_-]{43}$'
           OR (left(link_token, 5)='test.') IS DISTINCT FROM testing THEN
            RETURN NULL;
        END IF;
        link_digest := encode(sha256(
            int4send(14) || convert_to('family-link-v1', 'UTF8')
            || int4send(16) || uuid_send(campaign_row.id)
            || int4send(length(runtime_row.mode)) || convert_to(runtime_row.mode, 'UTF8')
            || int4send(32) || decode(translate(right(link_token, 43), '-_', '+/') || '=', 'base64')
        ), 'hex');
        IF testing THEN
            PERFORM 1 FROM public.stewardship_rehearsal_credential
                WHERE epoch_id=epoch AND token_digest=link_digest AND family_id=family_uuid
                FOR SHARE;
        ELSE
            PERFORM 1 FROM public.stewardship_family_token token
                JOIN public.stewardship_family_token_generation generation
                    ON generation.id=token.generation_id
                WHERE token.campaign_id=campaign_row.id
                    AND token.generation_id=campaign_row.active_token_generation_id
                    AND generation.credential_epoch=link_epoch AND generation.state='active'
                    AND token.destroyed_at IS NULL AND token.digest=link_digest
                    AND token.family_id=family_uuid
                FOR SHARE OF token;
        END IF;
        IF NOT FOUND THEN
            RETURN NULL;
        END IF;
    END IF;
    -- FAMILY_ABSOLUTE is 4 hours (accounts/session_policy.py).
    INSERT INTO public.stewardship_family_session(id, actor_id, correlation_id, version, mode,
        authenticated_at, last_activity_at, expires_at, family_id, session_id,
        rehearsal_epoch_id, credential_epoch, presence_section)
    VALUES (session_uuid, NULL, correlation, 1, runtime_row.mode, instant, instant,
        instant + interval '4 hours', family_uuid, session_key, epoch, link_epoch, '');
    RETURN session_uuid;
END $function$;

-- function stewardship_family_assisted_login_v1
CREATE OR REPLACE FUNCTION public.stewardship_family_assisted_login_v1(session_key character varying, family_uuid uuid, correlation uuid, code_digests jsonb, admin_session uuid)
 RETURNS uuid
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE
    runtime_row public.stewardship_system_configuration;
    campaign_row public.stewardship_campaign;
    config_row public.stewardship_campaign_configuration;
    credential_row public.stewardship_campaign_credentials;
    admin_row public.stewardship_portal_session;
    link_epoch uuid;
    matched uuid[];
    instant timestamptz := statement_timestamp();
    session_uuid uuid := gen_random_uuid();
BEGIN
    IF session_user<>'pk_stewardship_web' AND NOT pg_has_role(session_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE') THEN
        RAISE EXCEPTION 'Only the web login signs in through Open form' USING ERRCODE='42501';
    END IF;
    -- A code, for a fresh live Django session of this sign-in, as
    -- stewardship_family_login_v1 requires; Open form never uses a link.
    IF code_digests IS NULL OR family_uuid IS NULL OR correlation IS NULL
       OR admin_session IS NULL
       OR NOT EXISTS (SELECT 1 FROM public.django_session
                      WHERE django_session.session_key=stewardship_family_assisted_login_v1.session_key
                        AND expire_date>instant)
       OR EXISTS (SELECT 1 FROM public.stewardship_portal_session
                  WHERE session_id=stewardship_family_assisted_login_v1.session_key)
       OR EXISTS (SELECT 1 FROM public.stewardship_family_session
                  WHERE session_id=stewardship_family_assisted_login_v1.session_key) THEN
        RETURN NULL;
    END IF;
    -- The Admin whose hand-off this is: a live portal session of a current
    -- Administrator or Staff member (the roles that may open forms,
    -- accounts/assisted_entry.py may_open).
    SELECT * INTO admin_row FROM public.stewardship_portal_session
        WHERE id=admin_session FOR SHARE;
    IF admin_row.id IS NULL OR admin_row.revoked_at IS NOT NULL
       OR instant>=admin_row.expires_at
       OR instant>=admin_row.last_activity_at + interval '60 minutes'
       OR NOT public.stewardship_export_authorized_v1(admin_row.principal_id) THEN
        RETURN NULL;
    END IF;
    SELECT * INTO runtime_row FROM public.stewardship_system_configuration FOR SHARE;
    SELECT family_link_epoch INTO link_epoch FROM public.stewardship_credential_deployment FOR SHARE;
    SELECT * INTO campaign_row FROM public.stewardship_campaign WHERE id=runtime_row.current_campaign_id;
    SELECT * INTO config_row FROM public.stewardship_campaign_configuration
        WHERE id=campaign_row.active_configuration_id;
    SELECT * INTO credential_row FROM public.stewardship_campaign_credentials
        WHERE campaign_id=campaign_row.id FOR SHARE;
    -- The same admission as accounts/family_authentication.py _scope with
    -- campaigns/lifecycle.py staff_entry_admitted, checked at this statement.
    IF runtime_row.id IS NULL OR runtime_row.restore_review_required OR link_epoch IS NULL
       OR runtime_row.mode<>'production'
       OR campaign_row.id IS NULL OR config_row.id IS NULL OR credential_row.id IS NULL
       OR credential_row.go_live_gate OR credential_row.population_dirty
       OR public.stewardship_campaign_now_v1()<config_row.starts_at
       OR campaign_row.state NOT IN ('scheduled','active','closed')
       OR NOT EXISTS (SELECT 1 FROM public.stewardship_family_campaign
                      WHERE id=family_uuid AND campaign_id=campaign_row.id AND portal_eligible) THEN
        RETURN NULL;
    END IF;
    -- One MAC per accepted key, at most MAX_RING_KEYS (32,
    -- accounts/cryptography.py); the presented set must identify exactly
    -- this one eligible Family, as the Python lookup requires.
    IF jsonb_typeof(code_digests)<>'object'
       OR (SELECT count(*) FROM jsonb_object_keys(code_digests)) NOT BETWEEN 1 AND 32 THEN
        RETURN NULL;
    END IF;
    SELECT array_agg(DISTINCT mac.family_id) INTO matched
    FROM jsonb_each_text(code_digests) presented
    JOIN public.stewardship_family_code_mac mac
        ON mac.key_id=presented.key AND mac.digest=presented.value
        AND mac.campaign_id=campaign_row.id
    JOIN public.stewardship_family_campaign eligible
        ON eligible.id=mac.family_id AND eligible.portal_eligible;
    IF matched IS DISTINCT FROM ARRAY[family_uuid] THEN
        RETURN NULL;
    END IF;
    -- FAMILY_ABSOLUTE is 4 hours (accounts/session_policy.py).
    INSERT INTO public.stewardship_family_session(id, actor_id, correlation_id, version, mode,
        authenticated_at, last_activity_at, expires_at, family_id, session_id,
        rehearsal_epoch_id, credential_epoch, presence_section, assisted_by_id)
    VALUES (session_uuid, NULL, correlation, 1, runtime_row.mode, instant, instant,
        instant + interval '4 hours', family_uuid, session_key, NULL, link_epoch, '',
        admin_row.principal_id);
    RETURN session_uuid;
END $function$;

-- function stewardship_credential_scope_v1
CREATE OR REPLACE FUNCTION public.stewardship_credential_scope_v1()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE family_campaign uuid; epoch_campaign uuid; generation_campaign uuid;
BEGIN
    IF TG_TABLE_NAME='stewardship_family_code_mac' THEN
        IF TG_OP='UPDATE' THEN RAISE EXCEPTION 'MAC fingerprints are immutable' USING ERRCODE='23514'; END IF;
        SELECT campaign_id INTO family_campaign FROM stewardship_family_campaign WHERE id=NEW.family_id;
        IF NEW.campaign_id IS DISTINCT FROM family_campaign THEN
            RAISE EXCEPTION 'Fingerprint campaign must match Family' USING ERRCODE='23514'; END IF;
    ELSIF TG_TABLE_NAME='stewardship_family_token' THEN
        SELECT campaign_id INTO family_campaign FROM stewardship_family_campaign WHERE id=NEW.family_id;
        SELECT campaign_id INTO generation_campaign FROM stewardship_family_token_generation WHERE id=NEW.generation_id;
        IF NEW.campaign_id IS DISTINCT FROM family_campaign OR NEW.campaign_id IS DISTINCT FROM generation_campaign THEN
            RAISE EXCEPTION 'Token campaign scopes must agree' USING ERRCODE='23514'; END IF;
    ELSIF TG_TABLE_NAME='stewardship_rehearsal_credential' THEN
        SELECT campaign_id INTO family_campaign FROM stewardship_family_campaign WHERE id=NEW.family_id;
        SELECT campaign_id INTO epoch_campaign FROM stewardship_rehearsal_epoch WHERE id=NEW.epoch_id;
        IF family_campaign IS DISTINCT FROM epoch_campaign THEN
            RAISE EXCEPTION 'Rehearsal Family/campaign scopes must agree' USING ERRCODE='23514'; END IF;
    ELSIF TG_TABLE_NAME='stewardship_rehearsal_code_mac' THEN
        IF TG_OP='UPDATE' THEN RAISE EXCEPTION 'MAC fingerprints are immutable' USING ERRCODE='23514'; END IF;
        IF NOT EXISTS(SELECT 1 FROM stewardship_rehearsal_credential WHERE id=NEW.credential_id AND epoch_id=NEW.epoch_id) THEN
            RAISE EXCEPTION 'Rehearsal fingerprint scopes must agree' USING ERRCODE='23514'; END IF;
    ELSIF TG_TABLE_NAME='stewardship_family_session' THEN
        IF NEW.mode<>'testing' THEN RETURN NEW; END IF;
        SELECT campaign_id INTO family_campaign FROM stewardship_family_campaign WHERE id=NEW.family_id;
        SELECT campaign_id INTO epoch_campaign FROM stewardship_rehearsal_epoch WHERE id=NEW.rehearsal_epoch_id;
        IF family_campaign IS DISTINCT FROM epoch_campaign THEN
            RAISE EXCEPTION 'Family session epoch scope must agree' USING ERRCODE='23514'; END IF;
    ELSIF TG_TABLE_NAME='stewardship_campaign_credentials' THEN
        IF NEW.rehearsal_epoch_id IS NULL THEN RETURN NEW; END IF;
        IF NOT EXISTS(SELECT 1 FROM stewardship_rehearsal_epoch WHERE id=NEW.rehearsal_epoch_id AND campaign_id=NEW.campaign_id AND state='active') THEN
            RAISE EXCEPTION 'Current rehearsal epoch must be active in this campaign' USING ERRCODE='23514'; END IF;
    END IF;
    RETURN NEW;
END $function$;

-- function stewardship_family_mail_write_admitted_v1
CREATE OR REPLACE FUNCTION public.stewardship_family_mail_write_admitted_v1(table_name text, proposed jsonb, previous jsonb)
 RETURNS boolean
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE
    t public.stewardship_task_run%ROWTYPE;
    q public.stewardship_family_mail_preparation%ROWTYPE;
    o public.stewardship_schedule_occurrence%ROWTYPE;
    d public.stewardship_schedule_definition%ROWTYPE;
    c public.stewardship_campaign%ROWTYPE;
    r public.stewardship_system_configuration%ROWTYPE;
BEGIN
    IF table_name NOT IN ('stewardship_schedule_occurrence','stewardship_occurrence_transition',
        'stewardship_schedule_fulfillment','stewardship_outbox_message',
        'stewardship_outbox_render','stewardship_outbox_event',
        'stewardship_rehearsal_credential','stewardship_rehearsal_code_mac') THEN RETURN false; END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
        AND locktype='advisory' AND classid=736220 AND objid=1 AND objsubid=2
        AND mode='ExclusiveLock' AND granted) THEN RETURN false; END IF;
    SELECT * INTO t FROM public.stewardship_task_run
        WHERE id=(proposed->>'correlation_id')::uuid;
    IF t.id IS NULL OR t.task_type<>'family_mail_prepare' OR t.state<>'running'
       OR t.worker_id IS DISTINCT FROM (proposed->>'actor_id')::uuid
       OR t.lease_expires_at<=clock_timestamp() THEN RETURN false; END IF;
    SELECT * INTO q FROM public.stewardship_family_mail_preparation
        WHERE id=t.domain_request_id AND task_id=t.root_id;
    SELECT * INTO o FROM public.stewardship_schedule_occurrence WHERE id=q.occurrence_id;
    SELECT * INTO d FROM public.stewardship_schedule_definition WHERE id=o.definition_id;
    SELECT * INTO c FROM public.stewardship_campaign WHERE id=d.campaign_id;
    SELECT * INTO r FROM public.stewardship_system_configuration;
    IF q.id IS NULL OR o.id IS NULL OR c.id IS DISTINCT FROM r.current_campaign_id
       OR r.restore_review_required OR q.mode<>r.mode OR o.mode<>q.mode
       OR d.current_revision_id IS DISTINCT FROM o.revision_id
       OR (q.mode='production' AND c.delivery_paused)
       OR NOT EXISTS (SELECT 1 FROM public.stewardship_campaign_configuration p
           WHERE p.id=c.active_configuration_id
             AND public.stewardship_campaign_now_v1()>=p.starts_at
             AND public.stewardship_campaign_now_v1()<p.ends_at
             AND ((q.mode='testing' AND c.state='draft')
                OR (q.mode='production' AND c.state IN ('scheduled','active'))))
       OR EXISTS (SELECT 1 FROM public.stewardship_campaign_work_gate
           WHERE campaign_id=c.id AND state<>'released')
       OR (q.mode='production' AND EXISTS (SELECT 1 FROM public.stewardship_activation_catchup
           WHERE campaign_id=c.id AND completed_at IS NULL))
       OR NOT EXISTS (SELECT 1 FROM public.stewardship_campaign_credentials p
           WHERE p.campaign_id=c.id AND NOT p.go_live_gate
             AND (q.mode='production' OR EXISTS (
                 SELECT 1 FROM public.stewardship_rehearsal_epoch e
                 WHERE e.id=q.rehearsal_epoch_id AND e.id=p.rehearsal_epoch_id
                   AND e.campaign_id=c.id AND e.state='active')))
       THEN RETURN false; END IF;
    IF table_name='stewardship_rehearsal_credential' THEN
        RETURN previous IS NULL AND q.mode='testing'
           AND (proposed->>'epoch_id')::uuid=q.rehearsal_epoch_id
           AND o.target='family:'||(proposed->>'family_id')
           AND o.state='pending' AND o.outbox_id IS NULL;
    END IF;
    IF table_name='stewardship_rehearsal_code_mac' THEN
        RETURN previous IS NULL AND q.mode='testing' AND EXISTS (
            SELECT 1 FROM public.stewardship_rehearsal_credential credential
            WHERE credential.id=(proposed->>'credential_id')::uuid
              AND credential.epoch_id=(proposed->>'epoch_id')::uuid
              AND credential.epoch_id=q.rehearsal_epoch_id
              AND o.target='family:'||credential.family_id::text
              AND credential.correlation_id=t.id AND credential.actor_id=t.worker_id);
    END IF;
    IF table_name='stewardship_schedule_occurrence' THEN
        RETURN proposed->>'target'=o.target AND proposed->>'mode'=o.mode
           AND EXISTS (SELECT 1 FROM public.stewardship_schedule_definition other
               WHERE other.id=(proposed->>'definition_id')::uuid
                 AND other.campaign_id=c.id AND other.kind IN ('initial','reminder'))
           AND ((proposed->>'state' IN ('skipped','coalesced')
               AND previous->>'state'='pending' AND previous->>'outbox_id' IS NULL
               AND previous->>'task_id' IS NULL)
             OR ((proposed->>'id')::uuid=o.id
               AND (proposed->>'task_id')::uuid=t.id
               AND (proposed->>'fence')::bigint=t.fence
               AND (proposed->>'worker_id')::uuid=t.worker_id
               AND proposed->>'state' IN ('running','pending'))
             OR (previous IS NULL AND proposed->>'state'='pending'));
    END IF;
    IF table_name IN ('stewardship_occurrence_transition','stewardship_schedule_fulfillment') THEN
        RETURN EXISTS (SELECT 1 FROM public.stewardship_schedule_occurrence other
            JOIN public.stewardship_schedule_definition definition ON definition.id=other.definition_id
            WHERE other.id=(proposed->>'occurrence_id')::uuid
              AND definition.campaign_id=c.id AND other.target=o.target
              AND other.mode=q.mode AND definition.kind IN ('initial','reminder')
              AND (table_name<>'stewardship_occurrence_transition' OR (
                  other.version=(proposed->>'version')::bigint
                  AND other.state=proposed->>'after_state'
                  AND other.fence=(proposed->>'fence')::bigint
                  AND other.attempts=(proposed->>'attempts')::bigint
                  AND other.actor_id=(proposed->>'actor_id')::uuid
                  AND other.correlation_id=(proposed->>'correlation_id')::uuid)));
    END IF;
    IF o.task_id IS DISTINCT FROM t.id OR o.state<>'running' OR o.fence<>t.fence
       OR o.worker_id IS DISTINCT FROM t.worker_id OR o.lease_expires_at<=clock_timestamp()
       THEN RETURN false; END IF;
    IF table_name='stewardship_outbox_message' THEN
        RETURN previous IS NULL AND proposed->>'action'='created'
           AND proposed->>'state'='pending' AND (proposed->>'semantic_key')::uuid=o.id
           AND (proposed->>'campaign_id')::uuid=c.id AND proposed->>'mode'=q.mode
           AND proposed->>'purpose'=d.kind AND proposed->>'routing'=o.routing
           AND o.target='family:'||(proposed->>'family_id')
           AND (proposed->>'rehearsal_epoch_id')::uuid IS NOT DISTINCT FROM q.rehearsal_epoch_id
           AND proposed->>'credential_namespace'=CASE q.mode WHEN 'testing' THEN 'rehearsal' ELSE 'production' END
           AND (q.mode='testing' OR EXISTS (
               SELECT 1 FROM public.stewardship_family_token_generation generation
               JOIN public.stewardship_credential_deployment deployment
                 ON generation.credential_epoch=deployment.family_link_epoch
               WHERE generation.id=c.active_token_generation_id AND generation.state='active'
                 AND generation.id=(proposed->>'token_generation_id')::uuid
                 AND generation.credential_epoch=(proposed->>'credential_epoch_id')::uuid))
           AND EXISTS (SELECT 1 FROM public.stewardship_family_campaign f
               JOIN public.stewardship_campaign_credentials p ON p.campaign_id=f.campaign_id
               JOIN public.stewardship_source_current s ON s.snapshot_id=p.source_snapshot_id
               WHERE f.id=(proposed->>'family_id')::uuid AND f.campaign_id=c.id
                 AND f.active AND f.email_eligible AND f.email_deliverable
                 AND NOT p.population_dirty AND f.source_generation=s.generation
                 AND p.source_generation=s.generation
                 AND ((q.mode='production' AND f.effective_submission_id IS NULL)
                   OR (q.mode='testing' AND NOT EXISTS (
                       SELECT 1 FROM public.stewardship_submission sub
                       WHERE sub.family_id=f.id AND sub.mode='test'
                         AND sub.rehearsal_epoch_id=q.rehearsal_epoch_id))));
    END IF;
    RETURN previous IS NULL AND EXISTS (SELECT 1 FROM public.stewardship_outbox_message m
        WHERE m.id=(proposed->>'message_id')::uuid AND m.semantic_key=o.id
          AND m.correlation_id=t.id AND m.actor_id=t.worker_id AND m.state='pending'
          AND m.version=1 AND m.mode=q.mode
          AND ((table_name='stewardship_outbox_render' AND m.render_id=(proposed->>'id')::uuid
              AND public.stewardship_family_mail_render_admitted_v1(
                  proposed,m.family_id,r.active_configuration_id,o.revision_id,q.mode) IS TRUE)
            OR (table_name='stewardship_outbox_event' AND proposed->>'version'='1')));
END $function$;

-- function stewardship_family_test_write_admitted_v1
CREATE OR REPLACE FUNCTION public.stewardship_family_test_write_admitted_v1(table_name text, proposed jsonb)
 RETURNS boolean
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE t public.stewardship_task_run%ROWTYPE;
    q public.stewardship_family_mail_test%ROWTYPE;
    c public.stewardship_campaign%ROWTYPE;
    r public.stewardship_system_configuration%ROWTYPE;
    k public.stewardship_campaign_credentials%ROWTYPE;
    m public.stewardship_outbox_message%ROWTYPE;
BEGIN
    IF table_name NOT IN ('stewardship_outbox_message','stewardship_outbox_render',
        'stewardship_outbox_event','stewardship_rehearsal_credential',
        'stewardship_rehearsal_code_mac') THEN RETURN false; END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
        AND locktype='advisory' AND classid=736220 AND objid=1 AND objsubid=2
        AND mode='ExclusiveLock' AND granted) THEN RETURN false; END IF;
    SELECT * INTO t FROM public.stewardship_task_run WHERE id=(proposed->>'correlation_id')::uuid;
    IF t.id IS NULL OR t.task_type<>'family_mail_test' OR t.state<>'running'
       OR t.worker_id IS DISTINCT FROM (proposed->>'actor_id')::uuid
       OR t.lease_expires_at<=clock_timestamp() THEN RETURN false; END IF;
    SELECT * INTO q FROM public.stewardship_family_mail_test
        WHERE id=t.domain_request_id AND task_id=t.root_id;
    SELECT * INTO c FROM public.stewardship_campaign WHERE id=q.campaign_id;
    SELECT * INTO r FROM public.stewardship_system_configuration;
    SELECT * INTO k FROM public.stewardship_campaign_credentials WHERE campaign_id=c.id;
    -- The durable scope repeats the requesting Administrator's live authority
    -- and the active-configuration binding; a revoked Admin's ticket is not
    -- prepared even before the scheduler sweep has cancelled it.
    IF q.id IS NULL OR q.state<>'queued' OR c.id IS DISTINCT FROM r.current_campaign_id
       OR public.stewardship_family_test_scope_v1(q.configuration_id,q.campaign_id,
            q.template_id,q.requested_by_id,q.rehearsal_epoch_id) IS NOT TRUE
       OR r.restore_review_required OR k.population_dirty
       OR EXISTS (SELECT 1 FROM public.stewardship_campaign_work_gate
           WHERE campaign_id=c.id AND state<>'released')
       OR NOT EXISTS (SELECT 1 FROM public.stewardship_source_current s
           WHERE s.snapshot_id=k.source_snapshot_id AND s.generation=k.source_generation)
       THEN RETURN false; END IF;
    IF table_name='stewardship_rehearsal_credential' THEN
        RETURN (proposed->>'epoch_id')::uuid=q.rehearsal_epoch_id
           AND (proposed->>'family_id')::uuid=q.family_id;
    END IF;
    IF table_name='stewardship_rehearsal_code_mac' THEN
        RETURN EXISTS (SELECT 1 FROM public.stewardship_rehearsal_credential credential
            WHERE credential.id=(proposed->>'credential_id')::uuid
              AND credential.epoch_id=(proposed->>'epoch_id')::uuid
              AND credential.epoch_id=q.rehearsal_epoch_id AND credential.family_id=q.family_id
              AND credential.correlation_id=t.id AND credential.actor_id=t.worker_id);
    END IF;
    IF table_name='stewardship_outbox_message' THEN
        RETURN proposed->>'action'='created' AND proposed->>'state'='pending'
           AND (proposed->>'semantic_key')::uuid=q.id
           AND (proposed->>'campaign_id')::uuid=c.id AND proposed->>'mode'='testing'
           AND proposed->>'purpose'='family_test' AND proposed->>'routing'='testing_override'
           AND (proposed->>'family_id')::uuid=q.family_id
           AND (proposed->>'rehearsal_epoch_id')::uuid=q.rehearsal_epoch_id
           AND proposed->>'credential_namespace'='rehearsal'
           AND EXISTS (SELECT 1 FROM public.stewardship_family_campaign f
               JOIN public.stewardship_source_current s ON s.snapshot_id=k.source_snapshot_id
               WHERE f.id=q.family_id AND f.campaign_id=c.id
                 AND f.active AND f.portal_eligible AND f.email_eligible AND f.email_deliverable
                 AND f.source_generation=s.generation);
    END IF;
    SELECT * INTO m FROM public.stewardship_outbox_message WHERE id=(proposed->>'message_id')::uuid;
    IF m.id IS NULL OR m.semantic_key<>q.id OR m.purpose<>'family_test'
       OR m.correlation_id<>t.id OR m.actor_id IS DISTINCT FROM t.worker_id
       OR m.state<>'pending' OR m.version<>1 THEN RETURN false; END IF;
    IF table_name='stewardship_outbox_event' THEN RETURN proposed->>'version'='1'; END IF;
    RETURN m.render_id=(proposed->>'id')::uuid
       AND public.stewardship_family_test_render_admitted_v1(proposed,m.id) IS TRUE;
END $function$;

-- function stewardship_family_test_dispatch_live_v1
CREATE OR REPLACE FUNCTION public.stewardship_family_test_dispatch_live_v1(message uuid)
 RETURNS boolean
 LANGUAGE sql
 STABLE
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
    SELECT EXISTS (
        SELECT 1 FROM public.stewardship_outbox_message m
        JOIN public.stewardship_family_mail_test q ON q.id=m.semantic_key AND q.outbox_id=m.id
            AND q.campaign_id=m.campaign_id AND q.rehearsal_epoch_id=m.rehearsal_epoch_id
        JOIN public.stewardship_campaign c ON c.id=m.campaign_id
        JOIN public.stewardship_system_configuration r ON r.current_campaign_id=c.id
        JOIN public.stewardship_campaign_credentials k ON k.campaign_id=c.id
        JOIN public.stewardship_source_current source ON source.snapshot_id=k.source_snapshot_id
            AND source.generation=k.source_generation
        JOIN public.stewardship_family_campaign f ON f.id=m.family_id AND f.campaign_id=c.id
        WHERE m.id=message AND m.purpose='family_test' AND q.state='prepared'
          AND m.mode='testing' AND m.routing='testing_override' AND r.mode='testing' AND c.state='draft'
          AND m.credential_namespace='rehearsal' AND m.rehearsal_epoch_id=k.rehearsal_epoch_id
          AND EXISTS (SELECT 1 FROM public.stewardship_rehearsal_epoch e
              WHERE e.id=m.rehearsal_epoch_id AND e.campaign_id=c.id AND e.state='active')
          AND NOT r.restore_review_required AND NOT k.go_live_gate AND NOT k.population_dirty
          AND f.source_generation=source.generation
          AND f.active AND f.portal_eligible AND f.email_eligible AND f.email_deliverable
          AND NOT EXISTS (SELECT 1 FROM public.stewardship_campaign_work_gate gate
              WHERE gate.campaign_id=c.id AND gate.state<>'released')
          AND NOT EXISTS (SELECT 1 FROM public.stewardship_outbox_message unresolved
              WHERE unresolved.family_id=f.id AND unresolved.campaign_id=c.id AND unresolved.mode=m.mode
                AND unresolved.id<>m.id AND unresolved.state IN ('submitting','delivery_unknown'))
    )
$function$;

-- function stewardship_family_dispatch_live_v1
CREATE OR REPLACE FUNCTION public.stewardship_family_dispatch_live_v1(message uuid)
 RETURNS boolean
 LANGUAGE sql
 STABLE
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
    SELECT public.stewardship_receipt_dispatch_live_v1(message)
        OR public.stewardship_family_test_dispatch_live_v1(message) OR EXISTS (
        SELECT 1 FROM public.stewardship_outbox_message m
        JOIN public.stewardship_schedule_occurrence o ON o.id=m.semantic_key AND o.outbox_id=m.id
        JOIN public.stewardship_schedule_definition d ON d.id=o.definition_id
        JOIN public.stewardship_campaign c ON c.id=m.campaign_id
        JOIN public.stewardship_system_configuration r ON r.current_campaign_id=c.id
        JOIN public.stewardship_campaign_configuration p ON p.id=c.active_configuration_id
        JOIN public.stewardship_campaign_credentials k ON k.campaign_id=c.id
        JOIN public.stewardship_family_campaign f ON f.id=m.family_id AND f.campaign_id=c.id
        JOIN public.stewardship_source_current source ON source.singleton
        WHERE m.id=message AND d.kind=m.purpose AND d.campaign_id=c.id
          AND m.purpose IN ('initial','reminder') AND o.target='family:'||f.id::text
          AND o.mode=m.mode AND o.routing=m.routing AND r.mode=m.mode
          AND o.revision_id=d.current_revision_id AND o.state IN ('pending','running')
          AND o.due_at<=public.stewardship_campaign_now_v1()
          AND public.stewardship_campaign_now_v1()>=p.starts_at
          AND public.stewardship_campaign_now_v1()<p.ends_at
          AND NOT r.restore_review_required AND NOT k.go_live_gate AND NOT k.population_dirty
          AND k.source_snapshot_id=source.snapshot_id AND k.source_generation=source.generation
          AND f.source_generation=source.generation AND f.active AND f.email_eligible AND f.email_deliverable
          AND NOT EXISTS (SELECT 1 FROM public.stewardship_campaign_work_gate gate
              WHERE gate.campaign_id=c.id AND gate.state<>'released')
          AND NOT EXISTS (SELECT 1 FROM public.stewardship_restore_delivery_hold hold
              WHERE hold.definition_id=d.id AND hold.mode=m.mode AND hold.target=o.target
                AND hold.slot=o.slot AND hold.state IN ('unreviewed','assumed_delivered'))
          AND NOT EXISTS (SELECT 1 FROM public.stewardship_schedule_fulfillment covered
              WHERE covered.definition_id=d.id AND covered.mode=m.mode
                AND covered.target=o.target AND covered.slot=o.slot)
          AND NOT EXISTS (SELECT 1 FROM public.stewardship_outbox_message unresolved
              WHERE unresolved.family_id=f.id AND unresolved.campaign_id=c.id AND unresolved.mode=m.mode
                AND unresolved.id<>m.id AND unresolved.state IN ('submitting','delivery_unknown'))
          AND (m.purpose<>'reminder' OR NOT EXISTS (
              SELECT 1 FROM public.stewardship_restore_delivery_hold initial_hold
              JOIN public.stewardship_schedule_definition initial ON initial.id=initial_hold.definition_id
              WHERE initial.campaign_id=c.id AND initial.kind='initial' AND initial_hold.mode=m.mode
                AND initial_hold.target=o.target AND initial_hold.slot='once' AND initial_hold.state='unreviewed'))
          -- A held reminder sent again after a restore (#757) never goes out
          -- once a later reminder (removed since or not) reached the Family
          -- or is on its way: it would arrive out of order.
          AND (m.purpose<>'reminder' OR NOT EXISTS (
              SELECT 1 FROM public.stewardship_restore_delivery_hold resent
              WHERE resent.definition_id=d.id AND resent.mode=m.mode AND resent.target=o.target
                AND resent.slot=o.slot AND resent.state='resend_authorized')
            OR NOT EXISTS (
              SELECT 1 FROM public.stewardship_schedule_occurrence later
              JOIN public.stewardship_schedule_definition later_definition ON later_definition.id=later.definition_id
              WHERE later_definition.campaign_id=c.id AND later_definition.kind='reminder'
                AND later_definition.id<>d.id AND later.mode=m.mode AND later.target=o.target
                AND later.due_at>o.due_at
                AND (EXISTS (SELECT 1 FROM public.stewardship_outbox_message later_message
                        WHERE later_message.id=later.outbox_id
                          AND later_message.state IN ('submitting','delivery_unknown','delivered'))
                    OR EXISTS (SELECT 1 FROM public.stewardship_schedule_fulfillment later_sent
                        WHERE later_sent.occurrence_id=later.id AND later_sent.disposition='delivered'))))
          AND ((m.mode='testing' AND c.state='draft' AND m.credential_namespace='rehearsal'
                AND m.rehearsal_epoch_id=k.rehearsal_epoch_id
                AND EXISTS (SELECT 1 FROM public.stewardship_rehearsal_epoch e
                    WHERE e.id=m.rehearsal_epoch_id AND e.state='active')
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_submission sub
                    WHERE sub.family_id=f.id AND sub.mode='test' AND sub.rehearsal_epoch_id=m.rehearsal_epoch_id))
            OR (m.mode='production' AND c.state IN ('scheduled','active') AND NOT c.delivery_paused
                AND f.effective_submission_id IS NULL AND m.credential_namespace='production'
                AND m.token_generation_id=c.active_token_generation_id
                AND EXISTS (SELECT 1 FROM public.stewardship_family_token_generation generation
                    JOIN public.stewardship_credential_deployment deployment
                      ON deployment.family_link_epoch=generation.credential_epoch
                    WHERE generation.id=m.token_generation_id AND generation.state='active'
                      AND generation.credential_epoch=m.credential_epoch_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_activation_catchup demand
                    WHERE demand.campaign_id=c.id AND demand.completed_at IS NULL)))
    )
$function$;

-- function stewardship_delivery_retry_render_v1
CREATE OR REPLACE FUNCTION public.stewardship_delivery_retry_render_v1(message uuid, preparation jsonb, actor uuid, command uuid)
 RETURNS uuid
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE m public.stewardship_outbox_message%ROWTYPE; configuration uuid; revision uuid;
    content jsonb:=preparation->'render'; sealed jsonb:=preparation->'sealed'; rendering uuid:=gen_random_uuid();
BEGIN
    SELECT * INTO m FROM public.stewardship_outbox_message WHERE id=message;
    SELECT active_configuration_id INTO configuration FROM public.stewardship_system_configuration;
    SELECT revision_id INTO revision FROM public.stewardship_schedule_occurrence WHERE id=m.semantic_key;
    IF public.stewardship_delivery_retry_admitted_v1(message) IS NOT TRUE
       OR jsonb_typeof(preparation) IS DISTINCT FROM 'object'
       OR (m.purpose='receipt' AND preparation IS DISTINCT FROM '{"receipt":true}'::jsonb)
       OR (m.purpose='daily_digest' AND preparation IS DISTINCT FROM '{"daily_digest":true}'::jsonb)
       OR (m.purpose='weekly_digest' AND preparation IS DISTINCT FROM '{"weekly_digest":true}'::jsonb)
       OR (m.purpose='admin_report' AND preparation IS DISTINCT FROM '{"admin_report":true}'::jsonb)
       OR (m.purpose NOT IN ('receipt','daily_digest','weekly_digest','admin_report') AND (preparation-ARRAY['render','sealed']<>'{}'::jsonb
         OR jsonb_typeof(content) IS DISTINCT FROM 'object'
         OR jsonb_typeof(sealed) IS DISTINCT FROM 'object'
         OR public.stewardship_family_mail_render_admitted_v1(content,m.family_id,configuration,revision,m.mode) IS NOT TRUE
         OR sealed->>'sealed_substitutions' IS NULL OR sealed->>'sealed_key_id' IS NULL
         OR (m.mode='production' AND NOT EXISTS (
           SELECT 1 FROM public.stewardship_campaign c
           JOIN public.stewardship_family_token_generation g ON g.id=c.active_token_generation_id
           JOIN public.stewardship_credential_deployment d ON d.family_link_epoch=g.credential_epoch
           WHERE c.id=m.campaign_id AND g.id=(sealed->>'token_generation_id')::uuid
             AND g.state='active' AND g.credential_epoch=(sealed->>'credential_epoch_id')::uuid))))
    THEN RAISE EXCEPTION 'Retry requires fresh scoped preparation' USING ERRCODE='23514'; END IF;
    IF m.purpose='receipt' THEN
        content:=public.stewardship_receipt_seed_v1(m.family_id,configuration,m.mode);
    ELSIF m.purpose='daily_digest' THEN
        content:=public.stewardship_daily_digest_seed_v1(m.id,configuration);
    ELSIF m.purpose='weekly_digest' THEN
        content:=public.stewardship_weekly_digest_seed_v1(m.id,configuration);
    ELSIF m.purpose='admin_report' THEN
        content:=public.stewardship_report_email_seed_v1(m.id,configuration);
    END IF;
    INSERT INTO public.stewardship_outbox_render
        (id,actor_id,correlation_id,message_id,configuration_id,template_id,sender,reply_to,
         intended_recipients,routed_recipients,subject,html,text,payload_digest)
    VALUES(rendering,actor,command,m.id,configuration,(content->>'template_id')::uuid,
        content->>'sender',content->>'reply_to',content->'intended_recipients',content->'routed_recipients',
        content->>'subject',content->>'html',content->>'text',content->>'payload_digest');
    RETURN rendering;
END $function$;

-- function stewardship_dispatch_family_token_v1
CREATE OR REPLACE FUNCTION public.stewardship_dispatch_family_token_v1(wanted_message uuid, wanted_token uuid, claim_run uuid, claim_fence bigint, claim_worker uuid)
 RETURNS TABLE(ciphertext text, digest text)
 LANGUAGE sql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
    -- The message is unsent Family mail, and the caller's run is its live
    -- delivery claim (lease checked against the wall clock, after any lock
    -- wait, as lock_task_claim does).
    WITH claimed AS (
        SELECT m.id, m.mode, m.family_id, m.campaign_id, m.token_generation_id,
            m.rehearsal_epoch_id
        FROM public.stewardship_outbox_message m
        JOIN public.stewardship_task_run r ON r.id=claim_run
        WHERE m.id=wanted_message AND m.state IN ('pending','retry_wait')
          AND m.purpose IN ('initial','reminder','family_test')
          AND r.root_id=m.task_id AND r.domain_request_id=m.id
          AND r.task_type='outbox_delivery' AND r.state='running'
          AND r.fence=claim_fence AND r.worker_id=claim_worker
          AND r.lease_expires_at>clock_timestamp()
    )
    SELECT t.ciphertext, t.digest::text
    FROM claimed c
    JOIN public.stewardship_family_token t ON t.id=wanted_token
    WHERE c.mode='production' AND t.family_id=c.family_id
      AND t.campaign_id=c.campaign_id AND t.generation_id=c.token_generation_id
      AND t.destroyed_at IS NULL
    UNION ALL
    SELECT rc.token_ciphertext, rc.token_digest::text
    FROM claimed c
    JOIN public.stewardship_rehearsal_credential rc ON rc.id=wanted_token
    WHERE c.mode='testing' AND rc.family_id=c.family_id
      AND rc.epoch_id=c.rehearsal_epoch_id
$function$;

-- function stewardship_cleanup_inventory_v1
CREATE OR REPLACE FUNCTION public.stewardship_cleanup_inventory_v1(campaign_uuid uuid)
 RETURNS TABLE(category text, target_id uuid)
 LANGUAGE sql
 STABLE
AS $function$
    WITH epochs AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_rehearsal_epoch WHERE campaign_id=campaign_uuid
    ), responses AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_submission
        WHERE campaign_id=campaign_uuid AND mode='test'
          AND rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), baselines AS NOT MATERIALIZED (
        SELECT b.id FROM public.stewardship_family_form_baseline b
        JOIN public.stewardship_family_campaign f ON f.id=b.family_id
        WHERE f.campaign_id=campaign_uuid AND b.mode='test'
          AND b.rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), sessions AS NOT MATERIALIZED (
        SELECT s.id,s.session_id FROM public.stewardship_family_session s
        JOIN public.stewardship_family_campaign f ON f.id=s.family_id
        WHERE f.campaign_id=campaign_uuid AND s.mode='testing'
          AND s.rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), messages AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_outbox_message
        WHERE campaign_id=campaign_uuid AND mode='testing' AND routing='testing_override'
    ), occurrences AS NOT MATERIALIZED (
        SELECT o.id FROM public.stewardship_schedule_occurrence o
        JOIN public.stewardship_schedule_definition d ON d.id=o.definition_id
        WHERE d.campaign_id=campaign_uuid AND o.mode='testing' AND o.routing='testing_override'
    ), credentials AS NOT MATERIALIZED (
        SELECT c.id FROM public.stewardship_rehearsal_credential c
        JOIN public.stewardship_family_campaign f ON f.id=c.family_id
        WHERE f.campaign_id=campaign_uuid AND c.epoch_id IN (SELECT id FROM epochs)
    ), digest_snapshots AS NOT MATERIALIZED (
        SELECT s.id FROM public.stewardship_daily_digest_snapshot s
        JOIN public.stewardship_daily_digest_preparation p ON p.id=s.preparation_id
        WHERE s.campaign_id=campaign_uuid AND p.mode='testing'
          AND p.rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), digest_ready AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_daily_digest_ready
        WHERE snapshot_id IN (SELECT id FROM digest_snapshots)
    ), weekly_snapshots AS NOT MATERIALIZED (
        SELECT s.id FROM public.stewardship_weekly_digest_snapshot s
        JOIN public.stewardship_weekly_digest_preparation p ON p.id=s.preparation_id
        WHERE s.campaign_id=campaign_uuid AND p.mode='testing'
          AND p.rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), report_preparations AS NOT MATERIALIZED (
        -- Report emails (#1786): the rehearsal's sends. Their preparations
        -- are retained history, as the digests' are.
        SELECT id FROM public.stewardship_report_email_preparation
        WHERE campaign_id=campaign_uuid AND mode='testing'
          AND rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), report_snapshots AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_report_email_snapshot
        WHERE preparation_id IN (SELECT id FROM report_preparations)
    )
    SELECT 'baselines',id FROM baselines
    UNION ALL SELECT 'family_sessions',id FROM sessions
    UNION ALL SELECT 'session_data',id FROM sessions WHERE session_id IS NOT NULL
    UNION ALL SELECT 'submissions',id FROM responses
    UNION ALL SELECT 'proposals',id FROM public.stewardship_proposed_change
        WHERE submission_id IN (SELECT id FROM responses)
    UNION ALL SELECT 'ministry_requests',id FROM public.stewardship_ministry_request
        WHERE submission_id IN (SELECT id FROM responses)
    UNION ALL SELECT 'submission_receipts',id FROM public.stewardship_submission_receipt
        WHERE submission_id IN (SELECT id FROM responses)
    UNION ALL SELECT 'source_pins',id FROM public.stewardship_source_pin
        WHERE (parent_kind='submission' AND parent_id IN (SELECT id FROM responses))
           OR (parent_kind='form_baseline' AND parent_id IN (SELECT id FROM baselines))
           OR (parent_kind='digest' AND parent_id IN (SELECT id FROM digest_snapshots))
           OR (parent_kind='digest' AND parent_id IN (SELECT id FROM report_preparations))
    UNION ALL SELECT 'daily_digest_snapshots',id FROM digest_snapshots
    UNION ALL SELECT 'daily_digest_ready',id FROM digest_ready
    UNION ALL SELECT 'daily_digest_recipients',id FROM public.stewardship_daily_digest_recipient
        WHERE ready_id IN (SELECT id FROM digest_ready)
    UNION ALL SELECT 'daily_digest_fact_pins',id FROM public.stewardship_fact_pin
        WHERE parent_kind='digest' AND parent_id IN (SELECT id FROM digest_snapshots)
    UNION ALL SELECT 'weekly_digest_snapshots',id FROM weekly_snapshots
    UNION ALL SELECT 'weekly_digest_recipients',id FROM public.stewardship_weekly_digest_recipient
        WHERE snapshot_id IN (SELECT id FROM weekly_snapshots)
    UNION ALL SELECT 'report_email_snapshots',id FROM report_snapshots
    UNION ALL SELECT 'report_email_recipients',id FROM public.stewardship_report_email_recipient
        WHERE snapshot_id IN (SELECT id FROM report_snapshots)
    UNION ALL SELECT 'report_email_fact_pins',id FROM public.stewardship_fact_pin
        WHERE parent_kind='digest' AND parent_id IN (SELECT id FROM report_preparations)
    UNION ALL SELECT 'occurrences',id FROM occurrences
    UNION ALL SELECT 'recovery_replacements',id FROM public.stewardship_recovery_replacement
        WHERE previous_id IN (SELECT id FROM occurrences)
          AND replacement_id IN (SELECT id FROM occurrences)
    UNION ALL SELECT 'occurrence_events',id FROM public.stewardship_occurrence_transition
        WHERE occurrence_id IN (SELECT id FROM occurrences)
    UNION ALL SELECT 'schedule_fulfillments',f.id FROM public.stewardship_schedule_fulfillment f
        JOIN public.stewardship_schedule_definition d ON d.id=f.definition_id
        WHERE d.campaign_id=campaign_uuid AND f.mode='testing'
          AND f.occurrence_id IN (SELECT id FROM occurrences)
    UNION ALL SELECT 'outbox_messages',id FROM messages
    UNION ALL SELECT 'outbox_renders',id FROM public.stewardship_outbox_render
        WHERE message_id IN (SELECT id FROM messages)
    UNION ALL SELECT 'outbox_events',id FROM public.stewardship_outbox_event
        WHERE message_id IN (SELECT id FROM messages)
    UNION ALL SELECT 'rehearsal_credentials',id FROM credentials
    UNION ALL SELECT 'rehearsal_macs',id FROM public.stewardship_rehearsal_code_mac
        WHERE credential_id IN (SELECT id FROM credentials) AND epoch_id IN (SELECT id FROM epochs)
    UNION ALL SELECT 'prior_inventory_targets',i.id FROM public.stewardship_production_target i
        JOIN public.stewardship_production_request r ON r.id=i.request_id
        WHERE r.campaign_id=campaign_uuid AND r.state='cancelled'
    -- Testing Family engagement (#477; the table arrives in campaigns 0002,
    -- after this file, which function-body deferral allows at installation).
    UNION ALL SELECT 'engagement',e.id FROM public.stewardship_family_engagement e
        JOIN public.stewardship_family_campaign f ON f.id=e.family_id
        WHERE f.campaign_id=campaign_uuid AND e.mode='test'
          AND e.rehearsal_epoch_id IN (SELECT id FROM epochs)
$function$;

-- function stewardship_cleanup_relation_v1
CREATE OR REPLACE FUNCTION public.stewardship_cleanup_relation_v1(target_category text)
 RETURNS text
 LANGUAGE sql
 IMMUTABLE
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
    SELECT CASE target_category
        WHEN 'baselines' THEN 'stewardship_family_form_baseline'
        WHEN 'family_sessions' THEN 'stewardship_family_session'
        WHEN 'ministry_requests' THEN 'stewardship_ministry_request'
        WHEN 'occurrences' THEN 'stewardship_schedule_occurrence'
        WHEN 'occurrence_events' THEN 'stewardship_occurrence_transition'
        WHEN 'outbox_events' THEN 'stewardship_outbox_event'
        WHEN 'outbox_messages' THEN 'stewardship_outbox_message'
        WHEN 'outbox_renders' THEN 'stewardship_outbox_render'
        WHEN 'proposals' THEN 'stewardship_proposed_change'
        WHEN 'rehearsal_credentials' THEN 'stewardship_rehearsal_credential'
        WHEN 'rehearsal_macs' THEN 'stewardship_rehearsal_code_mac'
        WHEN 'schedule_fulfillments' THEN 'stewardship_schedule_fulfillment'
        WHEN 'source_pins' THEN 'stewardship_source_pin'
        WHEN 'submission_receipts' THEN 'stewardship_submission_receipt'
        WHEN 'submissions' THEN 'stewardship_submission'
        WHEN 'prior_inventory_targets' THEN 'stewardship_production_target'
        WHEN 'daily_digest_recipients' THEN 'stewardship_daily_digest_recipient'
        WHEN 'daily_digest_ready' THEN 'stewardship_daily_digest_ready'
        WHEN 'daily_digest_snapshots' THEN 'stewardship_daily_digest_snapshot'
        WHEN 'daily_digest_fact_pins' THEN 'stewardship_fact_pin'
        WHEN 'recovery_replacements' THEN 'stewardship_recovery_replacement'
        WHEN 'weekly_digest_recipients' THEN 'stewardship_weekly_digest_recipient'
        WHEN 'weekly_digest_snapshots' THEN 'stewardship_weekly_digest_snapshot'
        WHEN 'engagement' THEN 'stewardship_family_engagement'
        WHEN 'report_email_recipients' THEN 'stewardship_report_email_recipient'
        WHEN 'report_email_snapshots' THEN 'stewardship_report_email_snapshot'
        WHEN 'report_email_fact_pins' THEN 'stewardship_fact_pin'
        ELSE NULL END
$function$;

-- function stewardship_cleanup_batch_targets_v1
CREATE OR REPLACE FUNCTION public.stewardship_cleanup_batch_targets_v1(request_uuid uuid, maximum_rows integer)
 RETURNS TABLE(category text, target_id uuid)
 LANGUAGE plpgsql
 STABLE
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE
    candidate record;
    companion uuid;
    companion_category text;
    eligible boolean;
    used integer := 0;
    unit_size integer;
BEGIN
    IF maximum_rows NOT BETWEEN 1 AND 1000 THEN
        RAISE EXCEPTION 'Cleanup requires a bounded batch' USING ERRCODE='23514';
    END IF;
    -- The indexed durable cursor caps inspected candidates BEFORE evaluating
    -- dependencies. Scan-only checkpoints advance over blocked prefixes; the
    -- next sweep revisits parents whose children were deleted in earlier units.
    FOR candidate IN SELECT i.category,i.target_id
        FROM public.stewardship_cleanup_scan_window_v1(request_uuid,maximum_rows) i
        WHERE CASE i.category
            WHEN 'session_data' THEN false
            WHEN 'baselines' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_submission WHERE baseline_id=i.target_id)
            WHEN 'family_sessions' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_family_form_baseline WHERE family_session_id=i.target_id)
            WHEN 'source_pins' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_source_pin WHERE id=i.target_id
                  AND (parent_kind='form_baseline' OR (parent_kind='digest'
                    AND EXISTS(SELECT 1 FROM public.stewardship_daily_digest_snapshot WHERE id=parent_id))))
            WHEN 'daily_digest_ready' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_daily_digest_recipient WHERE ready_id=i.target_id)
            WHEN 'weekly_digest_snapshots' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_weekly_digest_recipient WHERE snapshot_id=i.target_id)
            WHEN 'daily_digest_fact_pins' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_fact_pin p
                JOIN public.stewardship_daily_digest_ready r ON r.snapshot_id=p.parent_id
                WHERE p.id=i.target_id)
            WHEN 'daily_digest_snapshots' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_daily_digest_ready WHERE snapshot_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_fact_pin
                    WHERE parent_kind='digest' AND parent_id=i.target_id)
            -- A report email's snapshot (#1786) goes after its recipients.
            WHEN 'report_email_snapshots' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_report_email_recipient WHERE snapshot_id=i.target_id)
            WHEN 'proposals' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_proposed_change WHERE superseded_by_id=i.target_id)
            WHEN 'ministry_requests' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_ministry_request WHERE superseded_by_id=i.target_id)
            WHEN 'rehearsal_credentials' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_rehearsal_code_mac WHERE credential_id=i.target_id)
            WHEN 'outbox_renders' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_outbox_message WHERE render_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_outbox_event WHERE render_id=i.target_id)
            WHEN 'outbox_messages' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_outbox_event WHERE message_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_submission_receipt WHERE outbox_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_daily_digest_recipient WHERE outbox_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_weekly_digest_recipient WHERE outbox_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_report_email_recipient WHERE outbox_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_outbox_render r
                    JOIN public.stewardship_outbox_message m ON m.id=r.message_id
                    WHERE m.id=i.target_id AND r.id<>m.render_id)
            WHEN 'submissions' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_proposed_change WHERE submission_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_ministry_request WHERE submission_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_submission_receipt WHERE submission_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_outbox_message WHERE semantic_key=i.target_id AND purpose='receipt')
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_source_pin WHERE parent_kind='submission' AND parent_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_submission WHERE prior_submission_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_family_form_baseline WHERE prior_submission_id=i.target_id)
            WHEN 'occurrences' THEN NOT EXISTS (
                SELECT 1 FROM public.stewardship_occurrence_transition WHERE occurrence_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_recovery_replacement
                    WHERE previous_id=i.target_id OR replacement_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_schedule_fulfillment WHERE occurrence_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_schedule_occurrence WHERE replacement_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_restore_delivery_hold WHERE recovery_occurrence_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_restore_hold_resolution WHERE recovery_occurrence_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_postclose_resolution WHERE occurrence_id=i.target_id)
                AND NOT EXISTS (SELECT 1 FROM public.stewardship_schedule_occurrence o
                    JOIN public.stewardship_outbox_message m ON m.id=o.outbox_id WHERE o.id=i.target_id)
            ELSE true END
        ORDER BY i.cursor_position
    LOOP
        EXIT WHEN used=maximum_rows;
        companion := NULL;
        companion_category := NULL;
        unit_size := 1;
        eligible := true;
        CASE candidate.category
        WHEN 'baselines' THEN
            SELECT id INTO companion FROM public.stewardship_source_pin
                WHERE parent_kind='form_baseline' AND parent_id=candidate.target_id;
            IF companion IS NOT NULL THEN
                companion_category := 'source_pins';
                unit_size := 2;
                eligible := EXISTS (SELECT 1 FROM public.stewardship_production_target i
                    WHERE i.request_id=request_uuid AND i.category=companion_category AND i.target_id=companion);
            END IF;
        WHEN 'family_sessions' THEN
            IF EXISTS (SELECT 1 FROM public.stewardship_production_target i
                WHERE i.request_id=request_uuid AND i.category='session_data' AND i.target_id=candidate.target_id) THEN
                companion := candidate.target_id;
                companion_category := 'session_data';
                unit_size := 2;
            END IF;
        WHEN 'daily_digest_snapshots' THEN
            -- A snapshot and its source pin form one indivisible private unit.
            -- Removing the snapshot alone would orphan the inventory selector.
            SELECT id INTO companion FROM public.stewardship_source_pin
                WHERE parent_kind='digest' AND parent_id=candidate.target_id;
            IF companion IS NOT NULL THEN
                companion_category := 'source_pins';
                unit_size := 2;
                eligible := EXISTS (SELECT 1 FROM public.stewardship_production_target i
                    WHERE i.request_id=request_uuid AND i.category=companion_category AND i.target_id=companion);
            END IF;
        WHEN 'outbox_messages' THEN
            SELECT render_id INTO companion FROM public.stewardship_outbox_message WHERE id=candidate.target_id;
            companion_category := 'outbox_renders';
            unit_size := 2;
            eligible := EXISTS (SELECT 1 FROM public.stewardship_production_target i
                    WHERE i.request_id=request_uuid AND i.category='outbox_renders' AND i.target_id=companion);
        ELSE NULL;
        END CASE;
        IF NOT eligible OR used+unit_size>maximum_rows THEN CONTINUE; END IF;
        IF companion IS NOT NULL THEN
            category := companion_category;
            target_id := companion;
            RETURN NEXT;
        END IF;
        category := candidate.category;
        target_id := candidate.target_id;
        RETURN NEXT;
        used := used+unit_size;
    END LOOP;
END $function$;

-- function stewardship_production_confirmation_guard_v1
CREATE OR REPLACE FUNCTION public.stewardship_production_confirmation_guard_v1()
 RETURNS trigger
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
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
END $function$;
