-- Frozen forward migration file 0231 (the repository-wide file sequence):
-- in Testing, the Family portal opens before the campaign's start (#3143;
-- architecture spec, "Testing use of real credentials"). This file is
-- installed by the Django migration that names it in FROZEN_SQL and must
-- never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and
-- checks each replaced baseline function's copy here against the baseline
-- (schema/delivery.sql and schema/guards.sql). Reversing needs its own
-- forward migration.
--
-- Testing admitted a Family's code, its link and Staff's Open form only
-- within the draft campaign's dates, and the rehearsal every Testing
-- session is bound to was created only then, so nobody could try the
-- Family form in the weeks before the start. Five functions repeated that
-- rule; each now drops only its lower bound, only for a Testing draft:
--   stewardship_family_mail_epoch_v1       the scheduler may create the
--       current draft's rehearsal at any time before its end
--   stewardship_family_login_v1            a Family's own code and link
--   stewardship_family_assisted_login_v1   Open form (0228's body)
--   stewardship_family_baseline_guard_v1   opening the form
--   stewardship_submission_guard_v1        the final submit
-- Everything else they check is unchanged: Production still waits for its
-- start, a Testing draft whose end has passed still refuses, and the draft,
-- rehearsal, restore-review, go-live, population, eligibility and
-- credential checks stay. No Testing mail goes out earlier: the functions
-- that plan, prepare and dispatch scheduled Family mail and digests check
-- the start themselves and are not touched here, and scheduled report
-- emails wait for it in reports/report_email_ownership.py.
--
-- CREATE OR REPLACE keeps each owner and grant but resets SECURITY DEFINER,
-- which the two sign-ins need, so it is stated again after each. No table,
-- row or index changes, and no temporary objects. The file ends with a DO
-- block that refuses to commit unless all five are installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' owner, grants and settings before the
-- replacement, compared in the DO block. A transaction-local setting holds
-- them, not a temporary table: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0231_acl', (
    SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
        ORDER BY p.proname),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN (
        'stewardship_family_mail_epoch_v1',
        'stewardship_family_login_v1',
        'stewardship_family_assisted_login_v1',
        'stewardship_family_baseline_guard_v1',
        'stewardship_submission_guard_v1')), true);

-- The scheduler's rehearsal initialization (baseline: schema/delivery.sql).
CREATE OR REPLACE FUNCTION public.stewardship_family_mail_epoch_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF current_user<>'pk_stewardship_scheduler' THEN RETURN NEW; END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
        AND locktype='advisory' AND classid=736229 AND objid=1 AND objsubid=2 AND granted)
       OR NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
        AND locktype='advisory' AND classid=736220 AND objid=1 AND objsubid=2 AND granted)
       OR NOT EXISTS (
           SELECT 1 FROM public.stewardship_campaign c
           JOIN public.stewardship_campaign_configuration p ON p.id=c.active_configuration_id
           JOIN public.stewardship_system_configuration r ON r.current_campaign_id=c.id
           JOIN public.stewardship_campaign_credentials population ON population.campaign_id=c.id
           JOIN public.stewardship_source_current source ON source.snapshot_id=population.source_snapshot_id
           WHERE c.id=NEW.campaign_id AND c.state='draft' AND r.mode='testing'
             AND NOT r.restore_review_required AND NOT population.go_live_gate
             AND NOT population.population_dirty AND population.rehearsal_epoch_id IS NULL
             AND population.source_generation=source.generation
             -- A Testing draft's rehearsal exists before its start too
             -- (#3143): scheduled mail keeps its own start check.
             AND public.stewardship_campaign_now_v1()<p.ends_at
             AND NOT EXISTS (SELECT 1 FROM public.stewardship_campaign_work_gate
                 WHERE campaign_id=c.id AND state<>'released')
       ) THEN
        RAISE EXCEPTION 'Scheduler rehearsal initialization is not admitted' USING ERRCODE='23514';
    END IF;
    IF TG_TABLE_NAME='stewardship_rehearsal_epoch' THEN
        IF TG_OP<>'INSERT' OR NEW.state<>'active' OR NEW.invalidated_at IS NOT NULL
           OR NEW.actor_id IS NULL OR NEW.correlation_id<>NEW.campaign_id THEN
            RAISE EXCEPTION 'Scheduler may only create a new active rehearsal' USING ERRCODE='23514';
        END IF;
    ELSE
        IF TG_OP<>'UPDATE' OR OLD.rehearsal_epoch_id IS NOT NULL
           OR NEW.rehearsal_epoch_id IS NULL
           OR (to_jsonb(NEW)-ARRAY['rehearsal_epoch_id','actor_id','correlation_id','version','updated_at'])
                IS DISTINCT FROM
              (to_jsonb(OLD)-ARRAY['rehearsal_epoch_id','actor_id','correlation_id','version','updated_at'])
           OR NOT EXISTS (SELECT 1 FROM public.stewardship_rehearsal_epoch e
               WHERE e.id=NEW.rehearsal_epoch_id AND e.campaign_id=NEW.campaign_id
                 AND e.state='active' AND e.actor_id=NEW.actor_id
                 AND e.correlation_id=NEW.correlation_id) THEN
            RAISE EXCEPTION 'Scheduler may only select a newly initialized rehearsal' USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;

-- A Family's own code and link (baseline: schema/guards.sql).
CREATE OR REPLACE FUNCTION public.stewardship_family_login_v1(session_key character varying, family_uuid uuid, correlation uuid, code_digests jsonb, link_token text) RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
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
    -- campaigns/lifecycle.py portal_admitted, checked at this statement:
    -- within the campaign's dates, or a Testing draft before its start
    -- (#3143).
    IF runtime_row.id IS NULL OR runtime_row.restore_review_required OR link_epoch IS NULL
       OR campaign_row.id IS NULL OR config_row.id IS NULL OR credential_row.id IS NULL
       OR credential_row.go_live_gate OR credential_row.population_dirty
       OR NOT ((testing OR config_row.starts_at<=public.stewardship_campaign_now_v1())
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
    ELSE
        -- accounts/cryptography.py token_digest: SHA-256 over length-prefixed
        -- purpose, campaign, the 'production' label and the 32-byte token
        -- payload. A Family's one link carries that label in both modes (#205).
        IF link_token !~ '^[A-Za-z0-9_-]{43}$' THEN
            RETURN NULL;
        END IF;
        link_digest := encode(sha256(
            int4send(14) || convert_to('family-link-v1', 'UTF8')
            || int4send(16) || uuid_send(campaign_row.id)
            || int4send(10) || convert_to('production', 'UTF8')
            || int4send(32) || decode(translate(link_token, '-_', '+/') || '=', 'base64')
        ), 'hex');
        PERFORM 1 FROM public.stewardship_family_token token
            JOIN public.stewardship_family_token_generation generation
                ON generation.id=token.generation_id
            WHERE token.campaign_id=campaign_row.id
                AND token.generation_id=campaign_row.active_token_generation_id
                AND generation.credential_epoch=link_epoch AND generation.state='active'
                AND token.destroyed_at IS NULL AND token.digest=link_digest
                AND token.family_id=family_uuid
            FOR SHARE OF token;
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
END $$;
ALTER FUNCTION public.stewardship_family_login_v1(character varying, uuid, uuid, jsonb, text) SECURITY DEFINER;

-- Open form's sign-in: 0228's body, which no baseline file holds.
CREATE OR REPLACE FUNCTION public.stewardship_family_assisted_login_v1(session_key character varying, family_uuid uuid, correlation uuid, code_digests jsonb, admin_session uuid) RETURNS uuid
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE
    runtime_row public.stewardship_system_configuration;
    campaign_row public.stewardship_campaign;
    config_row public.stewardship_campaign_configuration;
    credential_row public.stewardship_campaign_credentials;
    admin_row public.stewardship_portal_session;
    link_epoch uuid;
    testing boolean;
    epoch uuid;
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
    -- Administrator, or a Staff member with the Family pledges designation
    -- (#3018, migration 0228): those who may open forms
    -- (accounts/assisted_entry.py may_open).
    SELECT * INTO admin_row FROM public.stewardship_portal_session
        WHERE id=admin_session FOR SHARE;
    IF admin_row.id IS NULL OR admin_row.revoked_at IS NOT NULL
       OR instant>=admin_row.expires_at
       OR instant>=admin_row.last_activity_at + interval '60 minutes'
       -- The role check stays, as earlier migrations' checks read it.
       OR NOT public.stewardship_export_authorized_v1(admin_row.principal_id)
       OR NOT public.stewardship_pledges_authorized_v1(admin_row.principal_id) THEN
        RETURN NULL;
    END IF;
    SELECT * INTO runtime_row FROM public.stewardship_system_configuration FOR SHARE;
    SELECT family_link_epoch INTO link_epoch FROM public.stewardship_credential_deployment FOR SHARE;
    SELECT * INTO campaign_row FROM public.stewardship_campaign WHERE id=runtime_row.current_campaign_id;
    SELECT * INTO config_row FROM public.stewardship_campaign_configuration
        WHERE id=campaign_row.active_configuration_id;
    SELECT * INTO credential_row FROM public.stewardship_campaign_credentials
        WHERE campaign_id=campaign_row.id FOR SHARE;
    testing := runtime_row.mode='testing';
    epoch := CASE WHEN testing THEN credential_row.rehearsal_epoch_id END;
    -- The same admission as accounts/family_authentication.py _scope with
    -- campaigns/lifecycle.py staff_entry_admitted, checked at this statement.
    -- In Testing (#205) it is the Family's own sign-in's admission: the
    -- current draft until its end, before its start too (#3143), with its
    -- rehearsal.
    IF runtime_row.id IS NULL OR runtime_row.restore_review_required OR link_epoch IS NULL
       OR campaign_row.id IS NULL OR config_row.id IS NULL OR credential_row.id IS NULL
       OR credential_row.go_live_gate OR credential_row.population_dirty
       OR (NOT testing AND public.stewardship_campaign_now_v1()<config_row.starts_at)
       OR (testing AND (campaign_row.state<>'draft'
            OR public.stewardship_campaign_now_v1()>=config_row.ends_at
            OR NOT EXISTS (
                SELECT 1 FROM public.stewardship_rehearsal_epoch
                WHERE id=epoch AND campaign_id=campaign_row.id AND state='active')))
       OR (NOT testing AND campaign_row.state NOT IN ('scheduled','active','closed'))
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
        instant + interval '4 hours', family_uuid, session_key, epoch, link_epoch, '',
        admin_row.principal_id);
    RETURN session_uuid;
END $$;
ALTER FUNCTION public.stewardship_family_assisted_login_v1(character varying, uuid, uuid, jsonb, uuid) SECURITY DEFINER;

-- Opening the Family form (baseline: schema/guards.sql).
CREATE OR REPLACE FUNCTION public.stewardship_family_baseline_guard_v1() RETURNS trigger
    LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    session_row public.stewardship_family_session;
    runtime_row public.stewardship_system_configuration;
    family_row public.stewardship_family_campaign;
    campaign_row public.stewardship_campaign;
    campaign_config public.stewardship_campaign_configuration;
    credential_row public.stewardship_campaign_credentials;
    instant timestamptz := clock_timestamp();
    previous_id uuid;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
          AND classid=736220 AND objid=1 AND objsubid=2
          AND mode='ExclusiveLock' AND granted
    ) THEN
        RAISE EXCEPTION 'Form metadata requires ordered admission' USING ERRCODE='23514';
    END IF;
    IF TG_OP = 'DELETE' THEN
        IF public.stewardship_test_response_cleanup_v1(OLD.mode,OLD.rehearsal_epoch_id) THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION 'Form metadata deletion requires its retention owner' USING ERRCODE='23514';
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF OLD.state <> 'open' OR NEW.state = 'open'
           OR NEW.version <> OLD.version + 1
           OR (to_jsonb(NEW) - ARRAY['state','ended_at','version','updated_at'])
                IS DISTINCT FROM
              (to_jsonb(OLD) - ARRAY['state','ended_at','version','updated_at'])
           OR NEW.ended_at > instant THEN
            RAISE EXCEPTION 'Form metadata bindings are immutable' USING ERRCODE='23514';
        END IF;
        IF NEW.state = 'expired' AND NEW.expires_at > instant THEN
            RAISE EXCEPTION 'The form has not expired' USING ERRCODE='23514';
        END IF;
        NEW.updated_at := instant;
        RETURN NEW;
    END IF;
    SELECT * INTO runtime_row FROM public.stewardship_system_configuration FOR UPDATE;
    SELECT * INTO session_row FROM public.stewardship_family_session
        WHERE id=NEW.family_session_id FOR UPDATE;
    IF NOT FOUND OR session_row.family_id <> NEW.family_id
       OR session_row.revoked_at IS NOT NULL
       OR instant >= session_row.expires_at
       OR instant >= session_row.last_activity_at + interval '60 minutes'
       OR session_row.mode <> runtime_row.mode
       OR session_row.rehearsal_epoch_id IS DISTINCT FROM NEW.rehearsal_epoch_id
       OR NEW.mode <> (CASE session_row.mode WHEN 'testing' THEN 'test' ELSE 'live' END)
       OR NEW.expires_at > session_row.expires_at
       OR NEW.expires_at <= instant OR NEW.state <> 'open'
       OR NEW.version <> 1 OR NEW.actor_id IS DISTINCT FROM NEW.family_id
       OR NEW.configuration_id IS DISTINCT FROM runtime_row.active_configuration_id
       OR runtime_row.restore_review_required
       OR session_row.credential_epoch IS DISTINCT FROM
           (SELECT family_link_epoch FROM public.stewardship_credential_deployment)
    THEN
        RAISE EXCEPTION 'Form session admission is unavailable' USING ERRCODE='23514';
    END IF;
    SELECT * INTO family_row FROM public.stewardship_family_campaign
        WHERE id=NEW.family_id FOR UPDATE;
    SELECT * INTO campaign_row FROM public.stewardship_campaign
        WHERE id=family_row.campaign_id;
    SELECT * INTO campaign_config FROM public.stewardship_campaign_configuration
        WHERE id=campaign_row.active_configuration_id;
    SELECT * INTO credential_row FROM public.stewardship_campaign_credentials
        WHERE campaign_id=campaign_row.id;
    IF family_row.id IS NULL OR NOT family_row.portal_eligible
       OR campaign_row.id IS DISTINCT FROM runtime_row.current_campaign_id
       OR campaign_config.id IS NULL OR credential_row.id IS NULL
       OR credential_row.go_live_gate OR credential_row.population_dirty
       -- A live session Staff opened through Open form (assisted_by_id,
       -- which only stewardship_family_assisted_login_v1 sets) may also
       -- open the form after the campaign ends or closes (#2294); a
       -- Family's own session may not. A Testing draft's form opens
       -- before its start too (#3143).
       OR NOT ((NEW.mode='test' OR campaign_config.starts_at <= public.stewardship_campaign_now_v1())
               AND (public.stewardship_campaign_now_v1() < campaign_config.ends_at
                    OR (NEW.mode='live' AND session_row.assisted_by_id IS NOT NULL)))
       OR (NEW.mode='live' AND campaign_row.state NOT IN ('scheduled','active')
           AND (session_row.assisted_by_id IS NULL OR campaign_row.state<>'closed'))
       OR (NEW.mode='test' AND (campaign_row.state <> 'draft'
           OR credential_row.rehearsal_epoch_id IS DISTINCT FROM NEW.rehearsal_epoch_id
           OR NOT EXISTS (SELECT 1 FROM public.stewardship_rehearsal_epoch
                          WHERE id=NEW.rehearsal_epoch_id AND state='active')))
       OR NOT EXISTS (
           SELECT 1 FROM public.stewardship_source_current current_source
             JOIN public.stewardship_source_snapshot snapshot ON snapshot.id=current_source.snapshot_id
           WHERE snapshot.id=NEW.source_id AND snapshot.state='promoted'
             AND snapshot.compacted_at IS NULL
       )
    THEN
        RAISE EXCEPTION 'Form campaign or source admission is unavailable' USING ERRCODE='23514';
    END IF;
    SELECT id INTO previous_id FROM public.stewardship_submission
        WHERE family_id=NEW.family_id AND mode=NEW.mode
          AND rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
        ORDER BY family_version DESC LIMIT 1;
    IF previous_id IS DISTINCT FROM NEW.prior_submission_id THEN
        RAISE EXCEPTION 'The effective Family response changed' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;

-- The final submit (baseline: schema/guards.sql).
CREATE OR REPLACE FUNCTION public.stewardship_submission_guard_v1() RETURNS trigger
    LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    baseline public.stewardship_family_form_baseline;
    session_row public.stewardship_family_session;
    runtime_row public.stewardship_system_configuration;
    campaign_row public.stewardship_campaign;
    config_row public.stewardship_campaign_configuration;
    previous_id uuid;
    previous_version bigint;
    last_sequence bigint;
    member_key text;
    member_answer jsonb;
    member_proposed boolean;
    birth_value jsonb;
    field_name text;
    field_value jsonb;
    source_value jsonb;
    display_value text;
    allowed_fields text[] := ARRAY['prefix','first_name','middle_name','last_name','suffix','nickname',
        'maiden_name','birth_date','gender','email','home_phone','mobile_phone','work_phone','marital_status','language'];
BEGIN
    IF TG_OP <> 'INSERT' THEN
        IF TG_OP='DELETE' AND public.stewardship_test_response_cleanup_v1(OLD.mode,OLD.rehearsal_epoch_id) THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION 'Submission history is immutable' USING ERRCODE='23514';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
        AND locktype='advisory' AND classid=736220 AND objid=1 AND objsubid=2
        AND mode='ExclusiveLock' AND granted) THEN
        RAISE EXCEPTION 'Submission requires ordered admission' USING ERRCODE='23514';
    END IF;
    SELECT * INTO baseline FROM public.stewardship_family_form_baseline WHERE id=NEW.baseline_id FOR UPDATE;
    SELECT * INTO runtime_row FROM public.stewardship_system_configuration FOR UPDATE;
    SELECT * INTO session_row FROM public.stewardship_family_session WHERE id=baseline.family_session_id FOR UPDATE;
    SELECT * INTO campaign_row FROM public.stewardship_campaign WHERE id=NEW.campaign_id FOR UPDATE;
    SELECT * INTO config_row FROM public.stewardship_campaign_configuration WHERE id=campaign_row.active_configuration_id;
    -- The insertion statement owns the business instant; a Python preflight
    -- timestamp is not equal to the later INSERT's statement timestamp.
    NEW.submitted_at := public.stewardship_campaign_now_v1();
    NEW.submitted_on := (NEW.submitted_at AT TIME ZONE public.stewardship_timezone_name_v1(config_row.timezone))::date;
    IF baseline.id IS NULL OR baseline.state <> 'open' OR baseline.expires_at <= clock_timestamp()
        OR session_row.id IS NULL OR session_row.revoked_at IS NOT NULL
        OR session_row.expires_at <= clock_timestamp()
        OR session_row.last_activity_at + interval '60 minutes' <= clock_timestamp()
        OR NEW.family_id IS DISTINCT FROM baseline.family_id
        OR NEW.family_id IS DISTINCT FROM session_row.family_id
        OR NEW.actor_id IS DISTINCT FROM NEW.family_id
        OR NEW.mode IS DISTINCT FROM baseline.mode
        OR NEW.rehearsal_epoch_id IS DISTINCT FROM baseline.rehearsal_epoch_id
        OR NEW.rehearsal_epoch_id IS DISTINCT FROM session_row.rehearsal_epoch_id
        OR NEW.prior_submission_id IS DISTINCT FROM baseline.prior_submission_id
        OR NEW.reviewed_source_id IS DISTINCT FROM baseline.source_id
        OR NEW.form_schema IS DISTINCT FROM baseline.form_schema
        OR NEW.form_schema <> 'family-response-v1'
        OR NEW.configuration_id IS DISTINCT FROM runtime_row.active_configuration_id
        OR runtime_row.restore_review_required OR session_row.mode <> runtime_row.mode
        OR NEW.campaign_id IS DISTINCT FROM runtime_row.current_campaign_id
        OR config_row.id IS NULL OR campaign_row.id IS NULL
        OR NOT (config_row.values->'modules' OPERATOR(pg_catalog.<@) '["census","ministry","financial"]'::jsonb)
        OR NEW.submitted_on IS DISTINCT FROM (NEW.submitted_at AT TIME ZONE public.stewardship_timezone_name_v1(config_row.timezone))::date
        -- A Testing draft takes answers before its start too (#3143).
        OR (NEW.submitted_at < config_row.starts_at AND NEW.mode<>'test')
        -- Open form's session (assisted_by_id) may submit a live response
        -- after the campaign ends or closes (#2294); a Family's own may not.
        OR (NEW.submitted_at >= config_row.ends_at
            AND (NEW.mode<>'live' OR session_row.assisted_by_id IS NULL))
        OR (NOT (config_row.values->'modules' OPERATOR(pg_catalog.?) 'financial') AND NEW.annual_pledge IS NOT NULL)
        OR NOT EXISTS (SELECT 1 FROM public.stewardship_family_campaign
            WHERE id=NEW.family_id AND campaign_id=NEW.campaign_id AND portal_eligible)
        OR NOT EXISTS (SELECT 1 FROM public.stewardship_source_current
            WHERE snapshot_id=NEW.validation_source_id)
        OR session_row.credential_epoch IS DISTINCT FROM
            (SELECT family_link_epoch FROM public.stewardship_credential_deployment)
        OR NOT EXISTS (SELECT 1 FROM public.stewardship_campaign_credentials credentials
            WHERE credentials.campaign_id=NEW.campaign_id AND NOT go_live_gate AND NOT population_dirty
              AND ((NEW.mode='live' AND runtime_row.mode='production'
                    AND (campaign_row.state IN ('scheduled','active')
                         OR (campaign_row.state='closed' AND session_row.assisted_by_id IS NOT NULL)))
               OR (NEW.mode='test' AND runtime_row.mode='testing' AND campaign_row.state='draft'
                  AND credentials.rehearsal_epoch_id=NEW.rehearsal_epoch_id
                  AND EXISTS (SELECT 1 FROM public.stewardship_rehearsal_epoch
                      WHERE id=NEW.rehearsal_epoch_id AND state='active'))))
    THEN
        RAISE EXCEPTION 'Submission provenance or admission is unavailable' USING ERRCODE='23514';
    END IF;
    SELECT id,family_version INTO previous_id,previous_version FROM public.stewardship_submission
        WHERE family_id=NEW.family_id AND mode=NEW.mode
          AND rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
        ORDER BY family_version DESC LIMIT 1;
    SELECT coalesce(max(family_version),0) INTO previous_version FROM public.stewardship_submission
        WHERE family_id=NEW.family_id AND mode=NEW.mode;
    SELECT coalesce(max(campaign_sequence),0) INTO last_sequence FROM public.stewardship_submission
        WHERE campaign_id=NEW.campaign_id AND mode=NEW.mode;
    IF NEW.prior_submission_id IS DISTINCT FROM previous_id
        OR NEW.family_version <> coalesce(previous_version,0)+1
        OR NEW.campaign_sequence <> last_sequence+1
        OR jsonb_typeof(NEW.answers) <> 'object'
        OR NOT (NEW.answers OPERATOR(pg_catalog.?&) ARRAY['schema','family','members','proposed_members','ministries','additional_information','cannot_attend','service'])
        OR NEW.answers - ARRAY['schema','family','members','proposed_members','ministries','additional_information','financial','cannot_attend','service'] <> '{}'::jsonb
        OR jsonb_typeof(NEW.answers->'cannot_attend') <> 'boolean'
        OR NEW.answers->>'schema' IS DISTINCT FROM NEW.form_schema
        OR jsonb_typeof(NEW.answers->'family') <> 'object'
        OR jsonb_typeof(NEW.answers->'members') <> 'object'
        OR jsonb_typeof(NEW.answers->'proposed_members') <> 'object'
        OR jsonb_typeof(NEW.answers->'additional_information') <> 'string'
        OR length(NEW.answers->>'additional_information') > 5000
    THEN
        RAISE EXCEPTION 'Submission aggregate or sequence is invalid' USING ERRCODE='23514';
    END IF;
    IF config_row.values->'modules' OPERATOR(pg_catalog.?) 'financial' THEN
        PERFORM public.stewardship_response_financial_guard_v1(
            NEW.answers->'financial',config_row.values->'share_options',NEW.annual_pledge);
    ELSIF NEW.answers OPERATOR(pg_catalog.?) 'financial' THEN
        RAISE EXCEPTION 'Disabled financial module must omit its answers' USING ERRCODE='23514';
    END IF;
    IF config_row.values->'modules' OPERATOR(pg_catalog.?) 'census' THEN
    IF NOT ((NEW.answers->'family') OPERATOR(pg_catalog.?&) ARRAY['home_address','mailing_address','email_opt_out','mailing_same_as_home'])
       OR (NEW.answers->'family')-ARRAY['home_address','mailing_address','email_opt_out','mailing_same_as_home'] <> '{}'::jsonb
       OR jsonb_typeof(NEW.answers#>'{family,mailing_same_as_home}') IS DISTINCT FROM 'boolean'
    THEN
        RAISE EXCEPTION 'Submission household aggregate is invalid' USING ERRCODE='23514';
    END IF;
    PERFORM public.stewardship_response_address_guard_v1(NEW.answers#>'{family,home_address}');
    PERFORM public.stewardship_response_address_guard_v1(NEW.answers#>'{family,mailing_address}');
    PERFORM public.stewardship_response_comparison_v1('email_opt_out',NEW.answers#>'{family,email_opt_out}');
    ELSIF NEW.answers->'family' <> '{}'::jsonb OR NEW.answers->'proposed_members' <> '{}'::jsonb THEN
        RAISE EXCEPTION 'Disabled census must not contain editable answers' USING ERRCODE='23514';
    END IF;
    -- A response is a complete active household, not a patch or a caller-chosen
    -- list. These checks also protect direct exact-role writes outside Python.
    IF (SELECT coalesce(array_agg(key ORDER BY key),'{}'::text[]) FROM jsonb_object_keys(NEW.answers->'members') key)
       IS DISTINCT FROM (
           SELECT coalesce(array_agg(membership.source_key::text ORDER BY membership.source_key),'{}'::text[])
           FROM public.stewardship_snapshot_member membership
           JOIN public.stewardship_source_member member ON member.id=membership.payload_id
           JOIN public.stewardship_family_campaign family ON member.family_key=family.family_duid::text
           WHERE membership.snapshot_id=NEW.validation_source_id AND family.id=NEW.family_id
             AND member.canonical::jsonb->'active'='true'::jsonb
             AND member.canonical::jsonb->'deceased'='false'::jsonb) THEN
        RAISE EXCEPTION 'Submission must include the current active household' USING ERRCODE='23514';
    END IF;
    IF (SELECT count(*) FROM jsonb_object_keys(NEW.answers->'proposed_members')) > 100 THEN
        RAISE EXCEPTION 'Too many proposed household Members' USING ERRCODE='23514';
    END IF;
    FOR member_key,member_answer,member_proposed IN
        SELECT key,value,false FROM jsonb_each(NEW.answers->'members')
        UNION ALL SELECT key,value,true FROM jsonb_each(NEW.answers->'proposed_members') LOOP
        IF NOT (config_row.values->'modules' OPERATOR(pg_catalog.?) 'census') THEN
            IF member_answer <> '{}'::jsonb THEN
                RAISE EXCEPTION 'Disabled Member census must be empty' USING ERRCODE='23514';
            END IF;
            CONTINUE;
        END IF;
        IF member_proposed AND (member_key !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
           OR member_key='00000000-0000-0000-0000-000000000000') THEN
            RAISE EXCEPTION 'Proposed Member requires canonical local identity' USING ERRCODE='23514';
        END IF;
        IF NOT member_proposed AND jsonb_typeof(member_answer)='object'
           AND (member_answer OPERATOR(pg_catalog.?) 'moved_household' OR member_answer OPERATOR(pg_catalog.?) 'deceased_status') THEN
            IF member_answer->'confirmed' IS DISTINCT FROM 'true'::jsonb THEN
                RAISE EXCEPTION 'Terminal Member requires explicit confirmation' USING ERRCODE='23514';
            END IF;
            IF member_answer OPERATOR(pg_catalog.?) 'moved_household' THEN
                IF member_answer IS DISTINCT FROM '{"moved_household":true,"confirmed":true}'::jsonb THEN
                    RAISE EXCEPTION 'Moved household request has unexpected fields' USING ERRCODE='23514';
                END IF;
            ELSE
                IF NOT (member_answer OPERATOR(pg_catalog.?&) ARRAY['deceased_status','confirmed','death_date'])
                   OR member_answer-ARRAY['deceased_status','confirmed','death_date'] <> '{}'::jsonb
                   OR member_answer->'deceased_status' IS DISTINCT FROM 'true'::jsonb THEN
                    RAISE EXCEPTION 'Deceased request has unexpected fields' USING ERRCODE='23514';
                END IF;
                PERFORM public.stewardship_response_comparison_v1('death_date',member_answer->'death_date');
                birth_value := public.stewardship_response_field_source_v1(
                    NEW.validation_source_id,NEW.family_id,member_key,'birth_date');
                IF member_answer->'death_date'<>'null'::jsonb AND (
                    (member_answer->>'death_date')::date>NEW.submitted_on
                    OR (birth_value->'available'='true'::jsonb AND birth_value->'value'<>'null'::jsonb
                        AND (member_answer->>'death_date')::date<(birth_value->>'value')::date)) THEN
                    RAISE EXCEPTION 'Death date must respect recorded birth and parish day' USING ERRCODE='23514';
                END IF;
            END IF;
            CONTINUE;
        END IF;
        IF jsonb_typeof(member_answer)<>'object' OR NOT (member_answer OPERATOR(pg_catalog.?&) allowed_fields)
           OR member_answer-allowed_fields<>'{}'::jsonb THEN
            RAISE EXCEPTION 'Submission member fields are incomplete' USING ERRCODE='23514';
        END IF;
        FOR field_name,field_value IN SELECT * FROM jsonb_each(member_answer) LOOP
            source_value := CASE WHEN member_proposed THEN jsonb_build_object('available',false,'value',NULL)
                ELSE public.stewardship_response_field_source_v1(
                    NEW.validation_source_id,NEW.family_id,member_key,field_name) END;
            PERFORM public.stewardship_response_comparison_v1(field_name,field_value);
            IF field_name='birth_date' THEN
                IF field_value<>'null'::jsonb AND (field_value#>>'{}')::date>NEW.submitted_on THEN
                    RAISE EXCEPTION 'Member birth date cannot be in the future' USING ERRCODE='23514';
                END IF;
                CONTINUE;
            END IF;
            IF field_value='null'::jsonb THEN
                IF field_name IN ('first_name','last_name','gender','language')
                   OR (source_value->'available'='true'::jsonb AND source_value->'value'<>'null'::jsonb) THEN
                    RAISE EXCEPTION 'Member nullable field has no supported blank source' USING ERRCODE='23514';
                END IF;
                CONTINUE;
            END IF;
            display_value := CASE WHEN field_name IN ('home_phone','mobile_phone','work_phone')
                                  AND jsonb_typeof(field_value)='object'
                THEN field_value->>'display' ELSE field_value#>>'{}' END;
            IF length(display_value)>(CASE WHEN field_name='email' THEN 254 ELSE 100 END)
               OR display_value IS DISTINCT FROM public.stewardship_response_comparison_v1('first_name',to_jsonb(display_value))
               OR display_value ~ U&'[\0001-\001F\007F\0085\2028\2029]'
               OR (field_name IN ('first_name','last_name','gender','language') AND display_value='') THEN
                RAISE EXCEPTION 'Member text field is not normalized or complete' USING ERRCODE='23514';
            END IF;
            IF field_name='gender' AND display_value NOT IN ('Male','Female','Unspecified')
               AND public.stewardship_response_comparison_v1(field_name,field_value)
                   IS DISTINCT FROM public.stewardship_response_comparison_v1(field_name,source_value->'value') THEN
                RAISE EXCEPTION 'Member gender choice is invalid' USING ERRCODE='23514';
            END IF;
            IF field_name='marital_status' AND display_value NOT IN ('','Annulled','Divorced','Married','Single','Separated','Widowed')
               AND public.stewardship_response_comparison_v1(field_name,field_value)
                   IS DISTINCT FROM public.stewardship_response_comparison_v1(field_name,source_value->'value') THEN
                RAISE EXCEPTION 'Member marital choice is invalid' USING ERRCODE='23514';
            END IF;
            IF field_name IN ('home_phone','mobile_phone','work_phone') AND display_value<>''
               AND field_value IS DISTINCT FROM source_value->'value'
               AND coalesce(field_value->>'normalized','') !~ '^\+[1-9][0-9]{1,14}(;ext=[0-9]{1,12})?$' THEN
                RAISE EXCEPTION 'Member new phone must have an international comparison number' USING ERRCODE='23514';
            END IF;
        END LOOP;
    END LOOP;
    PERFORM public.stewardship_ministry_answers_guard_v1(NEW,config_row);
    PERFORM public.stewardship_service_answers_guard_v1(NEW,config_row);
    IF (NEW.answers#>>'{family,mailing_same_as_home}')::boolean
       AND (NEW.answers#>'{family,home_address}'='null'::jsonb
            OR public.stewardship_response_comparison_v1('home_address',NEW.answers#>'{family,home_address}')
               IS DISTINCT FROM public.stewardship_response_comparison_v1('mailing_address',NEW.answers#>'{family,mailing_address}'))
    THEN
        RAISE EXCEPTION 'Submission mailing choice requires matching addresses' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;

-- Refuse to commit unless each function admits a Testing draft before its
-- start, still refuses Production there and everyone after a Testing
-- draft's end, and kept its owner, grants, SECURITY DEFINER and search path.
DO $check$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid=to_regprocedure('public.stewardship_family_mail_epoch_v1()')
             AND NOT p.prosecdef
             AND strpos(p.prosrc, 'p.starts_at')=0
             AND strpos(p.prosrc, 'public.stewardship_campaign_now_v1()<p.ends_at')>0) THEN
        RAISE EXCEPTION 'Migration 0231: the rehearsal still waits for the campaign''s start';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid=to_regprocedure('public.stewardship_family_login_v1(character varying, uuid, uuid, jsonb, text)')
             AND p.prosecdef
             AND strpos(p.prosrc, '(testing OR config_row.starts_at<=public.stewardship_campaign_now_v1())')>0
             AND strpos(p.prosrc, 'public.stewardship_campaign_now_v1()<config_row.ends_at)')>0)
       OR NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid=to_regprocedure('public.stewardship_family_assisted_login_v1(character varying, uuid, uuid, jsonb, uuid)')
             AND p.prosecdef
             AND strpos(p.prosrc, '(NOT testing AND public.stewardship_campaign_now_v1()<config_row.starts_at)')>0
             AND strpos(p.prosrc, 'public.stewardship_campaign_now_v1()>=config_row.ends_at')>0
             AND strpos(p.prosrc, 'stewardship_pledges_authorized_v1(admin_row.principal_id)')>0) THEN
        RAISE EXCEPTION 'Migration 0231: a Family sign-in does not admit a Testing draft before its start as declared';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid=to_regprocedure('public.stewardship_family_baseline_guard_v1()')
             AND NOT p.prosecdef
             AND strpos(p.prosrc, '(NEW.mode=''test'' OR campaign_config.starts_at <= public.stewardship_campaign_now_v1())')>0)
       OR NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid=to_regprocedure('public.stewardship_submission_guard_v1()')
             AND NOT p.prosecdef
             AND strpos(p.prosrc, '(NEW.submitted_at < config_row.starts_at AND NEW.mode<>''test'')')>0) THEN
        RAISE EXCEPTION 'Migration 0231: the Family form does not admit a Testing draft before its start as declared';
    END IF;
    IF current_setting('stewardship.migration_0231_acl', true) IS DISTINCT FROM (
        SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
                ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
                ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
            ORDER BY p.proname),'')
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_family_mail_epoch_v1',
            'stewardship_family_login_v1',
            'stewardship_family_assisted_login_v1',
            'stewardship_family_baseline_guard_v1',
            'stewardship_submission_guard_v1')) THEN
        RAISE EXCEPTION 'Migration 0231: a replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
