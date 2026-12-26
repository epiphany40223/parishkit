-- Frozen forward migration file 0272 (the repository-wide file sequence,
-- assigned centrally): the check of the audit records' details in parts, so
-- that a later change stores only the part it changes (#3904).
--
-- This file is installed by its Django migration in the audit app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- Functions:
--   stewardship_safe_context_v1     replaced: it keeps its name, arguments,
--     owner, grants and settings, and so its callers: the CHECK constraints
--     audit_context_schema_safe and operational_context_safe, and
--     stewardship_due_work_health_v1. It passes four kinds on and holds the
--     others' keys itself
--   stewardship_context_action_v1   new: the kind action
--   stewardship_context_failure_v1  new: the kind failure
--   stewardship_context_timeout_v1  new: the kind timeout
--   stewardship_context_refusal_v1  new: the kind refusal, all its own rules
--   stewardship_context_value_v1    new: one key's value, for every kind but
--     refusal, by the rules that several kinds share or a small one has
--
-- Every rule is its text in 0265, the last definition, moved: every answer is
-- the same as before for every input. The new functions are the caller's (none
-- is SECURITY DEFINER), because a CHECK runs with the rights of whoever writes
-- the row; PUBLIC may execute them by default, as the replaced one.
--
-- No table, row, constraint or grant changes. Replacing the function takes no
-- lock on the two tables, and PostgreSQL does not check their rows again.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced function's grants, settings, owner and rights, compared in the
-- DO block. A transaction-local setting holds them: the migration login has no
-- TEMP privilege.
SELECT set_config('stewardship.migration_0272_acl', (
    SELECT count(*)||':'||coalesce(string_agg(coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';'),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_safe_context_v1'), true);

-- One key's value. A kind's own function checks its own keys first and asks
-- this one for the rest, so a key forgotten there must be a whole number.
CREATE FUNCTION public.stewardship_context_value_v1(key text, value jsonb) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $_$
DECLARE text_value text := value#>>'{}';
BEGIN
    IF key='outcome' THEN
        IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('started','succeeded','denied','failed','retry','cancelled','changed') THEN RETURN false; END IF;
    ELSIF key='reason' THEN
        IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('no_deliverable_recipient',
            'smtp_transient','smtp_unavailable','smtp_permanent','smtp_systemic','smtp_delivery_unknown',
            'preparation_failed','slack_not_sent','slack_delivery_unknown') THEN RETURN false; END IF;
    -- A failure's category and an incident's kind: identifier words whose
    -- closed sets Python owns (observability.FailureKind, IncidentKind).
    ELSIF key IN ('failure_kind','incident_kind') THEN
        IF jsonb_typeof(value)<>'string' OR text_value!~'^[a-z][a-z0-9_]{0,63}$' THEN RETURN false; END IF;
    ELSIF key='kind' THEN
        IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('start','close') THEN RETURN false; END IF;
    ELSIF key IN ('before_state','after_state') THEN
        IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('draft','scheduled','active','closed','archived',
            'purging','purge_cleanup_failed','purged') THEN RETURN false; END IF;
    ELSIF key='field' THEN
        IF jsonb_typeof(value)<>'string' OR text_value NOT IN (
            'prefix','first_name','middle_name','last_name','suffix','nickname',
            'maiden_name','birth_date','gender','email','home_phone',
            'mobile_phone','work_phone','marital_status','language','death_date'
        ) THEN RETURN false; END IF;
    ELSIF key IN ('family_duid','member_duid','ministry_duid') THEN
        IF jsonb_typeof(value)<>'number' OR text_value!~'^[0-9]{1,10}$' THEN RETURN false; END IF;
        IF text_value::numeric NOT BETWEEN 1 AND 2147483647 THEN RETURN false; END IF;
    ELSIF key='method' THEN
        IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('GET','HEAD','POST') THEN RETURN false; END IF;
    -- Work stopped by a time limit (#293): the task type and the limit.
    ELSIF key='task_type' THEN
        IF jsonb_typeof(value)<>'string' OR text_value!~'^[a-z][a-z0-9_]{0,63}$' THEN RETURN false; END IF;
    -- A failed Family submit's own keys (#3317); error_class is a dotted
    -- Python class name (observability.class_name_of). No other kind that
    -- comes here has them.
    ELSIF key IN ('route','error_class','sqlstate','mode') THEN
        IF jsonb_typeof(value)<>'string' OR text_value!~(CASE key
            WHEN 'route' THEN '^family:submit(:ministry)?$'
            WHEN 'error_class' THEN '^[A-Za-z_][A-Za-z0-9_.<>]{0,199}$'
            WHEN 'sqlstate' THEN '^[0-9A-Z]{5}$'
            ELSE '^(testing|production)$' END) THEN RETURN false; END IF;
    ELSIF key LIKE '%\_id' ESCAPE '\' THEN
        IF jsonb_typeof(value)<>'string' OR text_value!~'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN RETURN false; END IF;
    ELSIF key LIKE '%\_fingerprint' ESCAPE '\' THEN
        IF jsonb_typeof(value)<>'string' OR text_value!~'^[0-9a-f]{64}$' THEN RETURN false; END IF;
    ELSIF key='retryable' THEN
        IF jsonb_typeof(value)<>'boolean' THEN RETURN false; END IF;
    ELSE
        IF jsonb_typeof(value)<>'number' OR text_value!~'^[0-9]{1,19}$' THEN RETURN false; END IF;
        IF text_value::numeric>9223372036854775807 THEN RETURN false; END IF;
        IF key='status' AND text_value::numeric NOT BETWEEN 100 AND 599 THEN RETURN false; END IF;
    END IF;
    RETURN true;
END $_$;

CREATE FUNCTION public.stewardship_context_action_v1(payload jsonb) RETURNS boolean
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
            'organizations_unknown'];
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

-- What failed and what happens next (#633): a closed word for what
-- failed, the exception's category, the task, message and attempt,
-- a closed provider reason or HTTP status, and whether it retries;
-- a pk-admin command, and a generic verb's page (#2892); and, for a
-- shifted ParishSoft read, the check that found it, the collection
-- it was reading and, for a dangling reference, the record it names
-- (#2911).
CREATE FUNCTION public.stewardship_context_failure_v1(payload jsonb) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $_$
DECLARE allowed CONSTANT text[] := ARRAY['failure','failure_kind','task_id','task_type','message_id','version',
            'shift','collection','record_kind','record',
            'attempt','attempt_limit','retry_seconds','status','reason','count','outcome','command','page'];
        key text; value jsonb; text_value text;
BEGIN
    -- A page (#2892) belongs only to a generic verb's command, never to
    -- a route's refusal or a catalog command's entry.
    IF payload OPERATOR(pg_catalog.?) 'page'
       AND coalesce(payload->>'command','') NOT IN ('pages','get','post','help') THEN
        RETURN false;
    END IF;
    -- A shifted read's check and collection (#2911) belong only to the
    -- shifted_scan failure.
    IF (payload OPERATOR(pg_catalog.?) 'shift' OR payload OPERATOR(pg_catalog.?) 'collection')
       AND payload->>'failure' IS DISTINCT FROM 'shifted_scan' THEN
        RETURN false;
    END IF;
    -- The record a dangling reference names (#2911), its kind and numeric
    -- ParishSoft ID, belong only to that check, and always together.
    IF (payload OPERATOR(pg_catalog.?) 'record_kind' OR payload OPERATOR(pg_catalog.?) 'record')
       AND (payload->>'shift' IS DISTINCT FROM 'dangling_reference'
            OR NOT payload OPERATOR(pg_catalog.?&) ARRAY['record_kind','record']) THEN
        RETURN false;
    END IF;
    FOR key,value IN SELECT * FROM jsonb_each(payload) LOOP
        IF NOT key=ANY(allowed) THEN RETURN false; END IF;
        text_value=value#>>'{}';
        -- What failed (#633): a closed word (audit.schemas.FAILURES).
        IF key='failure' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('organization_mismatch','destructive_change',
                'shifted_scan','invalid_payload','incomplete_collection','invalid_response','lease_unavailable',
                'configuration_activating','configuration_busy','scope_changed','credential_unreadable',
                'credential_changed','provider_status','provider_timeout','provider_unreachable',
                'source_configuration','organization_changed','source_health_check','mail_health_check',
                'due_work_health_check','backup_health_check','export_cleanup','export_discard','fact_verification',
                'source_retention','family_engagement','alert_mail','security_mail','slack_alert',
                'smtp_systemic','smtp_unavailable','web_health_check','web_unresponsive',
                'admin_command','admin_command_outcome_unknown','digest_funnel_chart',
                'digest_activity_chart','digest_comparison_chart',
                'retry_refusal','report_facts','submit_health_check',
                'update_health_check','disk_health_check') THEN RETURN false; END IF;
        -- Which check found a shifted ParishSoft read, and the collection it
        -- was reading (#2911): closed words
        -- (parishsoft_pagination.SHIFT_CHECKS, SOURCE_COLLECTIONS).
        ELSIF key='shift' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('repeated_identity','total_changed',
                'order_discontinuous','count_mismatch','contact_list_short','dangling_reference',
                'giving_changed') THEN RETURN false; END IF;
        ELSIF key='collection' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('families','members',
                'member_contactinfos','family_workgroups','family_workgroup_memberships',
                'member_workgroups','member_workgroup_memberships','ministry_types',
                'ministry_roster','pledges','contributions') THEN RETURN false; END IF;
        -- The record a dangling reference names (#2911): a closed kind
        -- (source.canonical.RECORD_KINDS) and a positive ParishSoft ID,
        -- never a name.
        ELSIF key='record_kind' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('contribution','pledge','member',
                'ministry','roster_member','workgroup_family') THEN RETURN false; END IF;
        ELSIF key='record' THEN
            IF jsonb_typeof(value)<>'number' OR text_value!~'^[0-9]{1,19}$' THEN RETURN false; END IF;
            IF text_value::numeric NOT BETWEEN 1 AND 9223372036854775807 THEN RETURN false; END IF;
        -- An Admin command-line command (#617): its catalog name, lower-case
        -- words such as 'export create' (Python checks the catalog itself).
        ELSIF key='command' THEN
            IF jsonb_typeof(value)<>'string' OR length(text_value)>64
               OR text_value!~'^[a-z][a-z-]*( [a-z][a-z-]*){0,3}$' THEN RETURN false; END IF;
        -- A generic verb's page (#2892), as in a refusal; an action's page is a
        -- page number.
        ELSIF key='page' THEN
            IF jsonb_typeof(value)<>'string' OR text_value!~'^[a-z][a-z0-9_]{0,63}$' THEN RETURN false; END IF;
        ELSIF NOT public.stewardship_context_value_v1(key,value) THEN RETURN false;
        END IF;
    END LOOP;
    RETURN true;
END $_$;

CREATE FUNCTION public.stewardship_context_timeout_v1(payload jsonb) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $_$
DECLARE allowed CONSTANT text[] := ARRAY['task_id','task_type','attempt','limit_seconds','elapsed_seconds','what','helper','count','outcome'];
        key text; value jsonb; text_value text;
BEGIN
    FOR key,value IN SELECT * FROM jsonb_each(payload) LOOP
        IF NOT key=ANY(allowed) THEN RETURN false; END IF;
        text_value=value#>>'{}';
        IF key='what' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('read_guard','lease','retention_budget','drive_copy_budget',
                'drive_retry_budget','drive_request','drive_probe_wait',
                'statement_timeout','lock_timeout','transaction_timeout','mail_helper','source_helper','provider_check',
                'renewal_drain','control_lock','web_drain','web_heartbeat','configuration_activation','web_probe','source_load_budget',
                'archive_check','digest_chart','origin_check','backup_dump') THEN RETURN false; END IF;
        ELSIF key='helper' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('readiness_delivery_worker','readiness_notification_worker',
                'family_delivery_worker','digest_delivery_worker','weekly_delivery_worker','operational_mail_worker',
                'operational_slack_worker','security_mail_worker','provider_check_worker','parishsoft_http_worker',
                'archive_check_worker','chart_render_worker','origin_check_worker') THEN RETURN false; END IF;
        ELSIF NOT public.stewardship_context_value_v1(key,value) THEN RETURN false;
        END IF;
    END LOOP;
    RETURN true;
END $_$;

-- A refused Admin input (#1403): its page or command, server-owned
-- form and field names, error codes and the reason, never what was
-- submitted (audit.refusal_context).
CREATE FUNCTION public.stewardship_context_refusal_v1(payload jsonb) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $_$
DECLARE allowed CONSTANT text[] := ARRAY['route','command','page','method','status','form','fields','codes',
            'reason','exception_class','expected','actual','unexpected_count','mode','capped'];
        key text; value jsonb; text_value text; item jsonb;
BEGIN
    -- A refusal always says why and names exactly one of its page and its
    -- command; an exception class and an unexpected-field count belong
    -- only to their own reasons.
    IF NOT payload OPERATOR(pg_catalog.?) 'reason'
        OR (payload OPERATOR(pg_catalog.?) 'route')=(payload OPERATOR(pg_catalog.?) 'command')
        OR (payload OPERATOR(pg_catalog.?) 'exception_class' AND payload->>'reason' IS DISTINCT FROM 'unclassified')
        OR (payload OPERATOR(pg_catalog.?) 'unexpected_count' AND payload->>'reason' IS DISTINCT FROM 'unexpected_fields') THEN
        RETURN false;
    END IF;
    -- A page (#2892) belongs only to a generic verb's command, never to
    -- a route's refusal or a catalog command's entry.
    IF payload OPERATOR(pg_catalog.?) 'page'
       AND coalesce(payload->>'command','') NOT IN ('pages','get','post','help') THEN
        RETURN false;
    END IF;
    -- A refused Admin input (#1403), checked by its own rules: these keys
    -- mean something else in the other schemas. Identifiers share one
    -- shape (Python holds their closed sets); expected and actual are
    -- setting values such as zone names, never an address.
    FOR key,value IN SELECT * FROM jsonb_each(payload) LOOP
        IF NOT key=ANY(allowed) THEN RETURN false; END IF;
        text_value=value#>>'{}';
        IF key IN ('route','method','form','reason','exception_class') THEN
            IF jsonb_typeof(value)<>'string' OR text_value!~'^[a-z][a-z0-9_:-]{0,63}$' THEN RETURN false; END IF;
        ELSIF key='command' THEN
            IF jsonb_typeof(value)<>'string' OR length(text_value)>64
               OR text_value!~'^[a-z][a-z-]*( [a-z][a-z-]*){0,3}$' THEN RETURN false; END IF;
        -- A generic verb's page (#2892): an Admin URL name such as
        -- delivery_control (Python holds the registered names).
        ELSIF key='page' THEN
            IF jsonb_typeof(value)<>'string' OR text_value!~'^[a-z][a-z0-9_]{0,63}$' THEN RETURN false; END IF;
        ELSIF key IN ('fields','codes') THEN
            IF jsonb_typeof(value)<>'array' OR jsonb_array_length(value) NOT BETWEEN 1 AND 10 THEN RETURN false; END IF;
            FOR item IN SELECT * FROM jsonb_array_elements(value) LOOP
                IF jsonb_typeof(item)<>'string' OR item#>>'{}'!~'^[a-z][a-z0-9_:-]{0,63}$' THEN RETURN false; END IF;
            END LOOP;
        ELSIF key IN ('expected','actual') THEN
            IF jsonb_typeof(value)<>'string' OR text_value!~'^[A-Za-z0-9_+./-]{1,64}$' THEN RETURN false; END IF;
        ELSIF key='mode' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('testing','production') THEN RETURN false; END IF;
        ELSIF key='capped' THEN
            IF jsonb_typeof(value)<>'boolean' THEN RETURN false; END IF;
        ELSIF key='status' THEN
            IF jsonb_typeof(value)<>'number' OR text_value NOT IN ('400','403','404','409','410','422') THEN RETURN false; END IF;
        ELSE
            IF jsonb_typeof(value)<>'number' OR text_value!~'^[0-9]{1,4}$' THEN RETURN false; END IF;
        END IF;
    END LOOP;
    RETURN true;
END $_$;

CREATE OR REPLACE FUNCTION public.stewardship_safe_context_v1(schema_name text, payload jsonb) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $_$
DECLARE allowed text[]; key text; value jsonb;
BEGIN
    -- The closed list of keys of each kind of audit record. Four kinds have a
    -- function of their own, so that a change stores only that one (#3904). The
    -- others are here. stewardship_context_value_v1 checks the keys that several
    -- kinds share, and the small kinds' own; a key it does not name must be a
    -- whole number.
    IF jsonb_typeof(payload) IS DISTINCT FROM 'object' THEN RETURN false; END IF;
    IF schema_name='action' THEN RETURN public.stewardship_context_action_v1(payload); END IF;
    IF schema_name='failure' THEN RETURN public.stewardship_context_failure_v1(payload); END IF;
    IF schema_name='timeout' THEN RETURN public.stewardship_context_timeout_v1(payload); END IF;
    IF schema_name='refusal' THEN RETURN public.stewardship_context_refusal_v1(payload); END IF;
    allowed=CASE schema_name
        WHEN 'request' THEN ARRAY['method','status','outcome','source_fingerprint']
        WHEN 'task' THEN ARRAY['task_id','count','version','outcome']
        WHEN 'email' THEN ARRAY['message_id','recipient_count','outcome','reason']
        WHEN 'source' THEN ARRAY['snapshot_id','generation','count','outcome']
        WHEN 'member_source' THEN ARRAY['family_duid','member_duid','field']
        WHEN 'provider' THEN ARRAY['status','provider_fingerprint','outcome']
        WHEN 'exception' THEN ARRAY['outcome','retryable']
        WHEN 'boundary' THEN ARRAY['occurrence_id','kind','intended_unix_microseconds','actual_unix_microseconds','lag_microseconds','before_state','after_state']
        WHEN 'schedule' THEN ARRAY['definition_id','previous_revision_id','selected_revision_id','cancelled_messages','skipped_occurrences','failed_occurrences','delivered_slots']
        -- What made scheduled work late (#634): the task type, how many tasks
        -- and how late against which limit, or the Family send that stalled
        -- or overran, with its counts, how long since its last progress and
        -- how many other tasks were late in the same check.
        WHEN 'due_work' THEN ARRAY['task_type','count','lag_seconds','limit_seconds','definition_id','revision_id',
            'remaining_count','done_count','stall_seconds','elapsed_seconds','other_late_count',
            'occurrence_id','task_id']
        -- An operational incident that ended (#633): the incident, its kind,
        -- the entry that opened it, how long it lasted and how often it was seen.
        WHEN 'recovery' THEN ARRAY['incident_id','incident_kind','log_id','elapsed_seconds','count']
        -- A Family's submit that ended in an internal error (#3317): the
        -- route, the error's category, class and SQLSTATE, the Family DUID
        -- and the mode; never an answer, a name or the database's message.
        WHEN 'family_submit' THEN ARRAY['route','failure_kind','error_class','sqlstate','family_duid','mode']
        ELSE NULL END;
    IF allowed IS NULL THEN RETURN false; END IF;
    IF schema_name IN ('member_source','boundary') AND NOT payload OPERATOR(pg_catalog.?&) allowed THEN RETURN false; END IF;
    IF schema_name='family_submit' AND NOT payload OPERATOR(pg_catalog.?&) ARRAY['route','failure_kind','family_duid','mode'] THEN RETURN false; END IF;
    FOR key,value IN SELECT * FROM jsonb_each(payload) LOOP
        IF NOT key=ANY(allowed) THEN RETURN false; END IF;
        IF NOT public.stewardship_context_value_v1(key,value) THEN RETURN false; END IF;
    END LOOP;
    RETURN true;
END $_$;

DO $check$
DECLARE wrong text;
BEGIN
    -- One definition of each, run as its caller, with the answer, volatility,
    -- search path and body written here (the md5).
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND (p.proname LIKE 'stewardship\_context\_%'
              OR p.proname='stewardship_safe_context_v1'))<>6
       OR (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND NOT p.prosecdef AND NOT p.proisstrict AND p.provolatile='i'
          AND p.prorettype='boolean'::regtype
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND (p.proname, pg_get_function_identity_arguments(p.oid), md5(p.prosrc)) IN (
            ('stewardship_safe_context_v1','schema_name text, payload jsonb','b9205b8f1e07c03a5ae2336fad7df1d9'),
            ('stewardship_context_action_v1','payload jsonb','1749787fcd733d2f62f648d3e8375ea9'),
            ('stewardship_context_failure_v1','payload jsonb','24da50ffa4d36383e16f2f21c6f03a8e'),
            ('stewardship_context_timeout_v1','payload jsonb','c37e21452bd6c5f254892d39856b4809'),
            ('stewardship_context_refusal_v1','payload jsonb','d039e21300def787a1c9d67cb4707833'),
            ('stewardship_context_value_v1','key text, value jsonb','979c2bea4c71781c2f3e002e647c7738')
          ))<>6 THEN
        RAISE EXCEPTION 'Migration 0272: the six functions of the audit check are not installed as written';
    END IF;
    IF (SELECT count(*)||':'||coalesce(string_agg(coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';'),'')
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_safe_context_v1')
        IS DISTINCT FROM current_setting('stewardship.migration_0272_acl') THEN
        RAISE EXCEPTION 'Migration 0272 changed stewardship_safe_context_v1''s grants, owner or settings';
    END IF;
    -- Whoever writes a record runs every part: each has the replaced function's
    -- owner, and everyone may execute it.
    SELECT string_agg(p.proname,', ' ORDER BY p.proname) INTO wrong
      FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
     WHERE n.nspname='public' AND p.proname LIKE 'stewardship\_context\_%'
       AND (p.proowner<>(SELECT proowner FROM pg_proc
                WHERE oid='public.stewardship_safe_context_v1(text,jsonb)'::regprocedure)
            OR NOT has_function_privilege('public',p.oid,'EXECUTE'));
    IF wrong IS NOT NULL THEN
        RAISE EXCEPTION 'Migration 0272: not every login may run %, or its owner differs', wrong;
    END IF;
    IF (SELECT count(*) FROM pg_constraint
        WHERE (conrelid,conname) IN (
                ('public.stewardship_audit_context'::regclass,'audit_context_schema_safe'),
                ('public.stewardship_operational_log'::regclass,'operational_context_safe'))
          AND contype='c' AND convalidated
          AND position('stewardship_safe_context_v1(' IN pg_get_constraintdef(oid))>0)<>2 THEN
        RAISE EXCEPTION 'Migration 0272: a constraint does not call the audit check';
    END IF;
    -- Every kind is reached, and refuses a key it does not list.
    SELECT string_agg(kind,', ') INTO wrong FROM (VALUES
        ('request','{"method":"GET","status":200}'::jsonb),
        ('task','{"count":1,"outcome":"started"}'),
        ('email','{"recipient_count":1,"reason":"smtp_permanent"}'),
        ('source','{"generation":1}'),
        ('member_source','{"family_duid":1,"member_duid":2,"field":"email"}'),
        ('provider','{"status":503}'),
        ('exception','{"retryable":true}'),
        ('action','{"report_sort":"-family","count":1}'),
        ('boundary','{"occurrence_id":"00000000-0000-4000-8000-000000000001","kind":"start","intended_unix_microseconds":1,"actual_unix_microseconds":2,"lag_microseconds":1,"before_state":"scheduled","after_state":"active"}'),
        ('schedule','{"delivered_slots":0}'),
        ('timeout','{"what":"backup_dump","limit_seconds":1}'),
        ('due_work','{"task_type":"outbox_delivery","lag_seconds":1}'),
        ('failure','{"failure":"disk_health_check","outcome":"retry"}'),
        ('recovery','{"incident_kind":"disk_low","count":1}'),
        ('refusal','{"command":"post","page":"index","reason":"denied"}'),
        ('family_submit','{"route":"family:submit","failure_kind":"unexpected_failure","family_duid":1,"mode":"testing"}')
      ) AS sample(kind, context)
     WHERE public.stewardship_safe_context_v1(kind,context) IS DISTINCT FROM true
        OR public.stewardship_safe_context_v1(kind,context||'{"name":1}') IS DISTINCT FROM false;
    IF wrong IS NOT NULL THEN
        RAISE EXCEPTION 'Migration 0272: the audit check answers wrongly for %', wrong;
    END IF;
END
$check$;
