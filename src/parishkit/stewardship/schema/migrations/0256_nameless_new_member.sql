-- Frozen forward migration file 0256 (the repository-wide file sequence,
-- assigned by the coordinator): a Submit is accepted when ParishSoft listed a
-- new Member without a name or gender while the form was open (#3472; data
-- spec, "Last Submit wins"). This file is installed by its Django migration in
-- the responses app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and checks
-- the replaced function's copy here against the baseline (schema/guards.sql).
-- Reversing needs its own forward migration.
--
-- The submission guard, stewardship_submission_guard_v1, refused every blank
-- first name, last name and gender. It now lets one stand for an existing
-- Member when all of these hold, each read from the database's own rows:
--
--   * ParishSoft's value, in the snapshot the response is checked against, is
--     blank too, so the answer changes nothing and proposes nothing;
--   * the session's form that this Submit replaced, ended in this very
--     transaction, did not have the Member in its own snapshot's household.
--
-- What it cannot know is that the answers came from that page: which of the
-- session's forms was submitted is the application's word, as it is for every
-- response. The function is copied whole from 0240, its newest definition,
-- with that one block added; nothing else the guard checks changes. The rule
-- only widens, so responses already stored stay valid and are not touched.
--
-- It is a trigger function that runs as its invoker: no SECURITY DEFINER to
-- state again, and CREATE OR REPLACE keeps its owner and grants. No table,
-- row, trigger, index or grant changes, and no table is locked or read. The
-- file ends with a DO block that refuses to commit unless exactly this body
-- is installed with its owner, grants, rights and settings unchanged.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The function's grants, settings, owner, volatility and rights before the
-- replacement (with how many definitions there are), compared in the DO
-- block. A transaction-local setting holds them: the migration login has
-- no TEMP privilege.
SELECT set_config('stewardship.migration_0256_acl', (
    SELECT count(*)||':'||coalesce(string_agg(coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';'),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_submission_guard_v1'), true);

-- The final Submit's guard (baseline: schema/guards.sql).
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
            -- ParishSoft can list a Member without a name or gender while a
            -- form is open (#3472). Its page could not ask for them, so the
            -- blank stands, but only where ParishSoft has none either and the
            -- form that this Submit replaced did not list the Member. A
            -- session has one open form at a time, so that is the one form
            -- which ended in this transaction: an earlier form of the session,
            -- or one replaced by loading the page again, does not count. The
            -- source function gives NULL for anyone not in the household.
            IF field_name IN ('first_name','last_name','gender') AND NOT member_proposed
               AND coalesce(field_value#>>'{}','')='' THEN
                IF coalesce(public.stewardship_response_comparison_v1(field_name,source_value->'value'),'')=''
                   AND EXISTS (SELECT 1 FROM public.stewardship_family_form_baseline page
                       WHERE page.family_session_id=baseline.family_session_id AND page.state='replaced'
                         AND page.ended_at>=transaction_timestamp()
                         AND public.stewardship_response_field_source_v1(
                             page.source_id,NEW.family_id,member_key,field_name) IS NULL) THEN
                    CONTINUE;
                END IF;
            END IF;
            IF field_name='birth_date' THEN
                IF field_value<>'null'::jsonb AND (field_value#>>'{}')::date>NEW.submitted_on THEN
                    RAISE EXCEPTION 'Member birth date cannot be in the future' USING ERRCODE='23514';
                END IF;
                CONTINUE;
            END IF;
            IF field_value='null'::jsonb THEN
                -- The primary spoken language may be blank (#3258).
                IF field_name IN ('first_name','last_name','gender')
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
               OR (field_name IN ('first_name','last_name','gender') AND display_value='') THEN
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

DO $check$
BEGIN
    -- One definition, run as its invoker, with its fixed search path, and the
    -- body is 0240's with the new block (the md5).
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_submission_guard_v1'
          AND pg_get_function_identity_arguments(p.oid)=''
          AND NOT p.prosecdef AND p.provolatile='v'
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND md5(p.prosrc)='8c33da4016b2562afdd428468fa2378b')<>1
    THEN
        RAISE EXCEPTION 'Migration 0256: the submission guard is not installed as declared';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t
           WHERE t.tgrelid='public.stewardship_submission'::regclass
             AND t.tgname='stewardship_submission_guard' AND t.tgenabled='O'
             AND t.tgfoid=to_regprocedure('public.stewardship_submission_guard_v1()')) THEN
        RAISE EXCEPTION 'Migration 0256: the submission guard is not the trigger on responses';
    END IF;
    IF (SELECT count(*)||':'||coalesce(string_agg(coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';'),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_submission_guard_v1')
        IS DISTINCT FROM current_setting('stewardship.migration_0256_acl') THEN
        RAISE EXCEPTION 'Migration 0256 changed the submission guard''s grants, owner or settings';
    END IF;
END
$check$;
