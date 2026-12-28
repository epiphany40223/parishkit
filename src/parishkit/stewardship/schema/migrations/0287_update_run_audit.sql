-- Frozen forward migration file 0287 (the repository-wide file sequence): an
-- audit record may say what the server's updater did (#3214).
--
-- This file is installed by its Django migration in the audit app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- stewardship_context_action_v1, whole from its newest definition (0284), admits
-- four more keys in the kind action: update_from, update_to, update_step and
-- update_time. Each is held to one pattern, which update_status.RUN_FIELDS holds
-- too. Every other answer stays the same. It stays the caller's (not SECURITY
-- DEFINER), and CREATE OR REPLACE keeps its owner and grants; the closing DO block
-- compares them.
--
-- No table, row, constraint or grant changes, no lock on the two tables is taken,
-- and PostgreSQL does not check their rows again.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced function's grants, settings, owner and rights, compared in the
-- DO block. A transaction-local setting holds them: the migration login has no
-- TEMP privilege.
SELECT set_config('stewardship.migration_0287_acl', (
    SELECT count(*)||':'||coalesce(string_agg(coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';'),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_context_action_v1'), true);

CREATE OR REPLACE FUNCTION public.stewardship_context_action_v1(payload jsonb) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $_$
DECLARE allowed CONSTANT text[] := ARRAY['version','before_version','after_version','outcome','source_fingerprint','candidate_fingerprint','count',
            'matching_count','page','directory_reason','directory_phone','directory_response','directory_sort','directory_reach','search_used','exact_code_used','ministry_duid','ministry_duids','ministry_operational',
            'previous_ministry_duids','added_ministry_duids','removed_ministry_duids',
            'decision','review_reason','file_slug','previous_file_slug','file_kind','file_size','file_fingerprint',
            'report_mode','report_filter','talent_option_id','snapshot_id',
            'report_sort','directory_data_check','directory_response_columns',
            'archive_year','archive_days','archive_family_rows','void_reason','task_state',
            -- How old the Google sign-in was when a setup credential was
            -- sealed, in whole seconds (#1402; audit.schemas).
            'sign_in_age_seconds',
            -- An export's report kind and file format (#1398), so the audit
            -- log answers who exported what without its request row.
            'report','format',
            -- A report view the open page made by itself to bring newer
            -- figures in (#1620; audit.schemas): a boolean.
            'automatic',
            -- The author of a cancelled live end-date change (#2919;
            -- audit.schemas): the change request actor, a UUID as every
            -- _id key.
            'author_id',
            -- The setup wizard's ParishSoft organization choice (#1554;
            -- audit.schemas): the chosen organization ID and how many
            -- organizations the key reached, held no Families or were
            -- unknown, integers as every unlisted key. The verified-address
            -- check's two action keys (#2343), which followed these, were
            -- retired with that sign-in (#2387).
            'organization','organizations_reached','organizations_without_families',
            'organizations_unknown',
            -- The server's update settings after and before a save (#3214;
            -- update_policy.LINE): one line of closed words each.
            'update_settings','previous_update_settings',
            -- A run of the server's updater (#3214; update_status.RUN_FIELDS):
            -- its versions, the step it stopped at and its time.
            'update_from','update_to','update_step','update_time'];
        key text; value jsonb; text_value text;
        ministry jsonb; previous_ministry bigint;
BEGIN
    FOR key,value IN SELECT * FROM jsonb_each(payload) LOOP
        IF NOT key=ANY(allowed) THEN RETURN false; END IF;
        text_value=value#>>'{}';
        IF key IN ('ministry_duids','previous_ministry_duids','added_ministry_duids','removed_ministry_duids') THEN
            IF jsonb_typeof(value)<>'array' THEN RETURN false; END IF;
            previous_ministry:=0;
            FOR ministry IN SELECT * FROM jsonb_array_elements(value) LOOP
                IF jsonb_typeof(ministry)<>'number' OR ministry#>>'{}'!~'^[0-9]{1,10}$'
                THEN RETURN false; END IF;
                IF (ministry#>>'{}')::bigint NOT BETWEEN previous_ministry+1 AND 2147483647
                THEN RETURN false; END IF;
                previous_ministry:=(ministry#>>'{}')::bigint;
            END LOOP;
        -- An Administrator's decision on a suspended Chairperson seed: a closed
        -- word, and the reason entered for it, bounded text refused when it
        -- carries an address-like token, since this context holds no
        -- personal data.
        ELSIF key='decision' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('keep_role','restore','remove') THEN RETURN false; END IF;
        -- A discarded setup load (#1353): why it was discarded and how the
        -- load had ended (audit.schemas.VOID_REASONS, VOIDED_TASK_STATES).
        ELSIF key='void_reason' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('key_changed','organization_changed','reload') THEN RETURN false; END IF;
        ELSIF key='task_state' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('succeeded','failed') THEN RETURN false; END IF;
        -- An export's report kind and file format (#1398): the closed sets
        -- export_report_known admits (audit.schemas.EXPORT_REPORTS, EXPORT_FORMATS).
        ELSIF key='report' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('participation','additional_information',
                'family_directory','postal_outreach','ministry','financial','family_test_names',
                'family_timeline','campaign_comparison','campaign_archive') THEN RETURN false; END IF;
        ELSIF key='format' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('csv','xlsx','pdf','png') THEN RETURN false; END IF;
        -- The server's update settings (#3214): update_policy.LINE, whole. Which
        -- time zones there are is Python's to know; here a name has their form.
        ELSIF key IN ('update_settings','previous_update_settings') THEN
            IF jsonb_typeof(value)<>'string' OR text_value!~'^check=(on|off) install=(on|off) cadence=((hourly|daily) day=none|weekly day=(monday|tuesday|wednesday|thursday|friday|saturday|sunday)) window=([01][0-9]|2[0-3]):[0-5][0-9]-([01][0-9]|2[0-3]):[0-5][0-9] zone=[A-Za-z0-9_+-]{1,32}(/[A-Za-z0-9_+-]{1,32}){0,2} wait=([12]?[0-9]|30) hold=(on|off)$' THEN RETURN false; END IF;
        ELSIF key IN ('update_from','update_to','update_step','update_time') THEN
            IF jsonb_typeof(value)<>'string' OR text_value!~(CASE key
                WHEN 'update_step' THEN '^[a-z_]{1,40}$'
                WHEN 'update_time' THEN '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
                ELSE '^[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}$' END) THEN RETURN false; END IF;
        ELSIF key='review_reason' THEN
            IF jsonb_typeof(value)<>'string' OR length(text_value) NOT BETWEEN 1 AND 500
               OR position('@' in text_value)>0 THEN RETURN false; END IF;
        -- A hosted file (#346): its placeholder name and its stored type.
        ELSIF key IN ('file_slug','previous_file_slug') THEN
            IF jsonb_typeof(value)<>'string' OR length(text_value)>64
               OR text_value!~'^[a-z0-9]+(-[a-z0-9]+)*$' THEN RETURN false; END IF;
        ELSIF key='file_kind' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('pdf','docx','xlsx','pptx','png','jpeg') THEN RETURN false; END IF;
        -- An on-request report page or download (#556): the system mode it
        -- showed and its closed filter choice (audit.schemas.REPORT_FILTERS).
        ELSIF key='report_mode' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('production','testing') THEN RETURN false; END IF;
        ELSIF key='report_filter' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('all','invited','uninvited','progressed',
                'opened','followed','unfollowed','mailing-name','envelope','any','cannot_serve',
                'cannot_attend','option') THEN RETURN false; END IF;
        -- A response list's sort order (#851): its closed sort token, a column
        -- key ascending or '-key' descending (audit.schemas.REPORT_SORTS).
        ELSIF key='report_sort' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('family','-family',
                'duid','-duid','envelope','-envelope','submitted','-submitted',
                'submissions','-submissions','opened','-opened','progressed','-progressed',
                'invited','-invited','link','-link','last','-last','mailing','-mailing',
                'problem','-problem','staff_entered','-staff_entered') THEN RETURN false; END IF;
        ELSIF key IN ('search_used','exact_code_used','ministry_operational','directory_response_columns','automatic') THEN
            IF jsonb_typeof(value)<>'boolean' THEN RETURN false; END IF;
        ELSIF key='directory_reason' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('any','no_head','no_address','invalid_address','provider_refused','deliverable') THEN RETURN false; END IF;
        ELSIF key='directory_phone' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('any','yes','no') THEN RETURN false; END IF;
        -- The directory's Response filter (#933): its closed choices, plus the
        -- older yes and no that earlier entries recorded.
        ELSIF key='directory_response' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('any','yes','no','submitted',
                'more-than-once','started','progressed','opened-only','never-opened',
                'link-followed','link-not-followed','not-invited','not-submitted') THEN RETURN false; END IF;
        -- The directory's ParishSoft data to check filter (#933).
        ELSIF key='directory_data_check' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('any','anything','mailing-name','envelope') THEN RETURN false; END IF;
        ELSIF key='directory_sort' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('name','name_desc','duid','duid_desc',
                'invited','invited_desc','link','link_desc','opened','opened_desc',
                'progressed','progressed_desc','submitted','submitted_desc','last','last_desc',
                'submissions','submissions_desc','envelope','envelope_desc',
                'deliverable','deliverable_desc','responded','responded_desc') THEN RETURN false; END IF;
        -- How campaign mail can reach the listed Families (#388 L1).
        ELSIF key='directory_reach' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('any','email','mail','neither') THEN RETURN false; END IF;
        ELSIF NOT public.stewardship_context_value_v1(key,value) THEN RETURN false;
        END IF;
    END LOOP;
    RETURN true;
END $_$;

DO $check$
DECLARE wrong text;
BEGIN
    IF (SELECT count(*) FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_context_action_v1(jsonb)')
          AND NOT p.prosecdef AND p.provolatile='i'
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND md5(p.prosrc)='59ad1f00ef7e3b1225bcaf07971d2365')<>1 THEN
        RAISE EXCEPTION 'Migration 0287: stewardship_context_action_v1 is not installed as written';
    END IF;
    IF (SELECT count(*)||':'||coalesce(string_agg(coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';'),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_context_action_v1')
        IS DISTINCT FROM current_setting('stewardship.migration_0287_acl') THEN
        RAISE EXCEPTION 'Migration 0287 changed stewardship_context_action_v1''s grants, owner or settings';
    END IF;
    -- Through the check that the constraints call: the four keys, in this kind
    -- alone, and nothing but such values; and the settings as before.
    SELECT string_agg(kind||' '||context::text,'; ') INTO wrong FROM (VALUES
        ('action','{"update_from":"1.60.0","update_to":"1.61.0","update_step":"start_background","update_time":"2027-01-15T07:30:00Z"}'::jsonb,true),
        ('action','{"update_settings":"check=on install=off cadence=weekly day=sunday window=02:00-05:00 zone=America/New_York wait=2 hold=off"}',true),
        ('action','{"update_from":"1x60.0"}',false),
        ('action','{"update_to":"stewardship-v1.61.0"}',false),
        ('action','{"update_step":"start background"}',false),
        ('action','{"update_time":"yesterday"}',false),
        ('action','{"update_time":1}',false),
        ('task','{"update_to":"1.61.0"}',false)
      ) AS sample(kind, context, admitted)
     WHERE public.stewardship_safe_context_v1(kind,context) IS DISTINCT FROM admitted;
    IF wrong IS NOT NULL THEN
        RAISE EXCEPTION 'Migration 0287: the audit check answers wrongly for %', wrong;
    END IF;
END
$check$;
