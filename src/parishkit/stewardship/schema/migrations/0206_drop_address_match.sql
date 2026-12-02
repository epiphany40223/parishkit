-- Frozen forward migration file 0206 (the repository-wide file sequence):
-- drop the dormant schema of sign-in through another verified address
-- (#2343, removed by #2387; admin-portal spec "Login and denial behavior",
-- data spec "Administration user and policy"). This file is installed by
-- the Django migration that names it in FROZEN_SQL and must never change
-- once released; tests/stewardship/test_schema_migration_files.py pins its
-- digest and checks that its copies of the replaced baseline functions
-- equal the fresh-install baseline's (schema/functions.sql). Reversing
-- needs its own forward migration.
--
-- The Administrator dropped the feature (2026-11-06) before Production
-- ever turned it on; the code that wrote matches is gone, so the schema
-- that 0200, 0203 and 0204 added only waits to be explained. This file:
--
--   drops stewardship_grant_match_v1 (0204), its trigger on
--        stewardship_policy_security_event and its definer;
--   drops the security event's match columns (address_match_id,
--        account_email, replaced_account_email, replaced_login_at) with
--        their unique key, foreign key and three checks (0200, 0204), and
--        makes activation_id NOT NULL again, as before 0200;
--   replaces stewardship_security_content_v2 with 0043's body, which
--        0200 and 0204 widened (the Python twin, jobs/security_content.py,
--        changes in the same release);
--   replaces stewardship_portal_user_insert_v1 with 0030's body and
--        stewardship_portal_user_mutable_v1 with the baseline's body from
--        before 0200, keeping 0200's pinned search_path, then drops
--        stewardship_portal_user.sign_in_email: a sign-in again writes one
--        address;
--   drops stewardship_address_match (0200) with its two guards and
--        stewardship_address_in_use_v1;
--   replaces stewardship_safe_context_v1 with 0203's body less the
--        address_check and match_id action keys.
--
-- Nothing is migrated: the file first refuses to run while any match, any
-- match column value, any account acting as an address other than its
-- sign-in address, or any audit or operational context with either
-- retired key exists. Every database this release reaches has none,
-- because no release that wrote them ever had the setting on in
-- Production. The replaced functions keep their owner, grants and trigger
-- bindings (CREATE OR REPLACE), and none is SECURITY DEFINER. The file
-- ends with a DO block that refuses to commit unless all of it is
-- installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- Refuse rather than lose anything: each of these could only exist if a
-- verified-address match had been made. The context scans are one pass
-- each over the action-schema rows, once.
DO $pre$
BEGIN
    IF EXISTS (SELECT 1 FROM public.stewardship_address_match)
       OR EXISTS (SELECT 1 FROM public.stewardship_policy_security_event
                  WHERE kind='address_matched' OR address_match_id IS NOT NULL
                     OR account_email IS NOT NULL
                     OR replaced_account_email IS NOT NULL
                     OR replaced_login_at IS NOT NULL)
       OR EXISTS (SELECT 1 FROM public.stewardship_portal_user
                  WHERE sign_in_email IS DISTINCT FROM email) THEN
        RAISE EXCEPTION 'Migration 0206: a verified-address match or its security event exists, or an account signs in with an address other than its own; this release cannot drop them. Nothing was changed. Keep the previous release running and report this; a local or test database can be reset instead.'
            USING ERRCODE='55000';
    END IF;
    IF EXISTS (SELECT 1 FROM public.stewardship_audit_context
               WHERE schema='action'
                 AND context OPERATOR(pg_catalog.?|) ARRAY['address_check','match_id'])
       OR EXISTS (SELECT 1 FROM public.stewardship_operational_log
                  WHERE schema='action'
                    AND context OPERATOR(pg_catalog.?|) ARRAY['address_check','match_id']) THEN
        RAISE EXCEPTION 'Migration 0206: an audit context records a verified-address check; this release cannot retire its keys. Nothing was changed. Keep the previous release running and report this; a local or test database can be reset instead.'
            USING ERRCODE='55000';
    END IF;
END
$pre$;

-- The replaced functions' grants before the replacement, compared in the
-- DO block. A transaction-local setting holds them, not a temporary table:
-- the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0206_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default'), ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public'
      AND p.proname IN ('stewardship_safe_context_v1','stewardship_security_content_v2',
                        'stewardship_portal_user_insert_v1',
                        'stewardship_portal_user_mutable_v1')), true);

-- 0204's grant trigger names the matched account of a grant; it goes
-- first, so no security event insert reads the match table again.
DROP TRIGGER stewardship_grant_match_v1 ON public.stewardship_policy_security_event;
DROP FUNCTION public.stewardship_grant_match_v1();

-- The security event's match columns, with every constraint 0200 and 0204
-- put on them. Every row has an activation (the pre-check refused a match
-- event), so activation_id is NOT NULL again.
ALTER TABLE public.stewardship_policy_security_event
    DROP CONSTRAINT policy_security_event_account,
    DROP CONSTRAINT policy_security_event_replaced,
    DROP CONSTRAINT policy_security_event_source,
    DROP CONSTRAINT stewardship_policy_security_event_address_match_id_key,
    DROP CONSTRAINT "stewardship_policy_s_address_match_id_4e8e7c5a_fk_stewardsh",
    DROP COLUMN address_match_id,
    DROP COLUMN account_email,
    DROP COLUMN replaced_account_email,
    DROP COLUMN replaced_login_at,
    ALTER COLUMN activation_id SET NOT NULL;

-- stewardship_security_content_v2, 0043_alert_local_time.sql's body: no
-- address_matched kind and no "Signs in through Google account" row.
CREATE OR REPLACE FUNCTION public.stewardship_security_content_v2(event uuid, deployment_mode text,
    configuration uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE e stewardship_policy_security_event%ROWTYPE; title text; actor text;
    instruction text; labels text[]; vals text[]; body text; html text; i integer;
BEGIN
    IF deployment_mode IS NULL OR deployment_mode NOT IN ('testing','production') THEN
      RAISE EXCEPTION 'Security alert mode is invalid' USING ERRCODE='23514'; END IF;
    SELECT * INTO STRICT e FROM stewardship_policy_security_event WHERE id=event;
    title:=CASE e.kind
      WHEN 'administrator_granted' THEN 'Administrator added to an exact address'
      WHEN 'domain_created' THEN 'Hosted-domain rule created'
      WHEN 'domain_staff_granted' THEN 'Staff added to a hosted-domain rule'
      WHEN 'backup_key_replaced' THEN 'Backup encryption key replaced'
    END;
    IF title IS NULL THEN RAISE EXCEPTION 'Security alert kind is invalid' USING ERRCODE='23514'; END IF;
    SELECT email INTO actor FROM stewardship_portal_user WHERE id=e.actor_id;
    IF e.kind='backup_key_replaced' THEN
      instruction:='An Administrator replaced the public key that backups are encrypted '
        'with. From the next backup on, only the matching private key can open them. '
        'If the parish key holder did not plan this, replace the key again with the '
        'parish key and ask the server operator to check the newest backup. If you '
        'can still sign in as an Administrator, acknowledge it on the Admin dashboard; '
        'it stays there until an Administrator other than the one who made the change '
        'does. If you no longer can, contact the parish or its other Administrators.';
      labels:=ARRAY['Key before','Key after','By','When','Deployment mode',
        'Event reference'];
      vals:=ARRAY[COALESCE(e.before_roles->>0,'not known'),e.after_roles->>0,
        COALESCE(actor,'Operator recovery'),
        stewardship_alert_time_v1(e.created_at,configuration),
        initcap(deployment_mode),e.id::text];
    ELSE
    instruction:='This change to who may sign in took effect on activation. Acknowledge it '
      'on the Admin dashboard; it stays there until an Administrator who existed '
      'before the change does.';
    labels:=ARRAY['Target','Roles before','Roles after','By','When','Deployment mode',
      'Event reference'];
    vals:=ARRAY[e.target,stewardship_security_role_words_v1(e.before_roles),
      stewardship_security_role_words_v1(e.after_roles),COALESCE(actor,'Operator recovery'),
      stewardship_alert_time_v1(e.created_at,configuration),
      initcap(deployment_mode),e.id::text];
    END IF;
    body:=title||E'\n\n'||instruction||E'\n\n';
    html:='<h2>'||title||'</h2><p>'||instruction||'</p><dl>';
    FOR i IN 1..array_length(labels,1) LOOP
      body:=body||CASE WHEN i>1 THEN E'\n' ELSE '' END||labels[i]||': '||vals[i];
      html:=html||'<dt>'||labels[i]||'</dt><dd>'||stewardship_security_escape_v1(vals[i])||'</dd>';
    END LOOP;
    RETURN jsonb_build_object('subject','['||upper(deployment_mode)||'] SECURITY: '||title,
      'html',html||'</dl>','text',body);
END $$;

-- stewardship_portal_user_insert_v1, 0030_portal_user_insert_guard.sql's
-- body: a new row no longer names a sign-in address.
CREATE OR REPLACE FUNCTION public.stewardship_portal_user_insert_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF pg_has_role(current_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE') THEN
        RETURN NEW;
    END IF;
    IF current_user<>'pk_stewardship_web' THEN
        RAISE EXCEPTION 'Only the web login records portal users' USING ERRCODE='42501';
    END IF;
    IF NEW.verified_at < transaction_timestamp()
       OR NEW.verified_at > statement_timestamp()
       OR NEW.disabled
       OR NEW.version<>1
       OR NEW.actor_id IS NOT NULL
       OR btrim(NEW.google_subject)=''
       OR btrim(NEW.email)='' THEN
        RAISE EXCEPTION 'A portal user insert needs an enabled new row with a verification inside this transaction'
            USING ERRCODE='23514';
    END IF;
    NEW.created_at := statement_timestamp();
    NEW.updated_at := statement_timestamp();
    RETURN NEW;
END $$;

-- stewardship_portal_user_mutable_v1, the baseline's body from before 0200
-- (schema/functions.sql carries this same text) with 0200's pinned
-- search_path: email is again the one address claim, and the match table
-- is no longer read. Still an invoker, so no ALTER follows.
CREATE OR REPLACE FUNCTION public.stewardship_portal_user_mutable_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
            BEGIN
                IF NEW."id" IS DISTINCT FROM OLD."id" OR NEW."created_at" IS DISTINCT FROM OLD."created_at" OR NEW."google_subject" IS DISTINCT FROM OLD."google_subject" THEN
                    RAISE EXCEPTION 'Record identity and bindings are immutable'
                        USING ERRCODE = '23514';
                END IF;
                -- #306 M2: disabling is one-way. No path re-enables an
                -- account; a future Administrator path needs its own evidence.
                IF OLD."disabled" AND NOT NEW."disabled" THEN
                    RAISE EXCEPTION 'A disabled portal user cannot be re-enabled'
                        USING ERRCODE = '23514';
                END IF;
                -- #306 M2: the email and hosted-domain claims change only with
                -- a re-verification stamped in this same transaction, as the
                -- Google sign-in callback does; verified_at only advances.
                IF (NEW."email", NEW."hosted_domain", NEW."verified_at")
                   IS DISTINCT FROM (OLD."email", OLD."hosted_domain", OLD."verified_at")
                   AND (NEW."verified_at" <= OLD."verified_at"
                        OR NEW."verified_at" < transaction_timestamp()
                        OR NEW."verified_at" > statement_timestamp()) THEN
                    RAISE EXCEPTION 'Identity claims change only with a fresh verification'
                        USING ERRCODE = '23514';
                END IF;
                IF NEW.version IS DISTINCT FROM OLD.version + 1 THEN
                    RAISE EXCEPTION 'Every update must advance the record version'
                        USING ERRCODE = '23514';
                END IF;
                NEW.updated_at := statement_timestamp();
                RETURN NEW;
            END;
            $$;

-- The sign-in address column; no guard reads it now.
ALTER TABLE public.stewardship_portal_user DROP COLUMN sign_in_email;

-- The match table (its triggers, indexes, checks and foreign key go with
-- it), then its guards and the in-use definer, which nothing calls now.
DROP TABLE public.stewardship_address_match;
DROP FUNCTION public.stewardship_address_match_guard_v1();
DROP FUNCTION public.stewardship_address_match_mutable_v1();
DROP FUNCTION public.stewardship_address_in_use_v1(text, uuid);

-- stewardship_safe_context_v1, 0203_address_check_context.sql's body
-- without the address_check and match_id action keys (that baseline copy
-- is schema/functions.sql's). Still SECURITY INVOKER and IMMUTABLE with its
-- pinned search_path; the pre-check found no row that uses either key.
CREATE OR REPLACE FUNCTION public.stewardship_safe_context_v1(schema_name text, payload jsonb) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $_$
DECLARE allowed text[]; key text; value jsonb; text_value text;
        ministry jsonb; previous_ministry bigint; item jsonb;
BEGIN
    allowed=CASE schema_name
        WHEN 'request' THEN ARRAY['method','status','outcome','source_fingerprint']
        WHEN 'task' THEN ARRAY['task_id','count','version','outcome']
        WHEN 'email' THEN ARRAY['message_id','recipient_count','outcome','reason']
        WHEN 'source' THEN ARRAY['snapshot_id','generation','count','outcome']
        WHEN 'member_source' THEN ARRAY['family_duid','member_duid','field']
        WHEN 'provider' THEN ARRAY['status','provider_fingerprint','outcome']
        WHEN 'exception' THEN ARRAY['outcome','retryable']
        WHEN 'action' THEN ARRAY['version','before_version','after_version','outcome','source_fingerprint','candidate_fingerprint','count',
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
            -- The setup wizard's ParishSoft organization choice (#1554;
            -- audit.schemas): the chosen organization ID and how many
            -- organizations the key reached, held no Families or were
            -- unknown, integers as every unlisted key. The verified-address
            -- check's two action keys (#2343), which followed these, were
            -- retired with that sign-in (#2387).
            'organization','organizations_reached','organizations_without_families',
            'organizations_unknown']
        WHEN 'boundary' THEN ARRAY['occurrence_id','kind','intended_unix_microseconds','actual_unix_microseconds','lag_microseconds','before_state','after_state']
        WHEN 'schedule' THEN ARRAY['definition_id','previous_revision_id','selected_revision_id','cancelled_messages','skipped_occurrences','failed_occurrences','delivered_slots']
        WHEN 'timeout' THEN ARRAY['task_id','task_type','attempt','limit_seconds','elapsed_seconds','what','helper','count','outcome']
        -- What made scheduled work late (#634): the task type, how many tasks
        -- and how late against which limit, or the Family send that stalled
        -- or overran, with its counts, how long since its last progress and
        -- how many other tasks were late in the same check.
        WHEN 'due_work' THEN ARRAY['task_type','count','lag_seconds','limit_seconds','definition_id','revision_id',
            'remaining_count','done_count','stall_seconds','elapsed_seconds','other_late_count',
            'occurrence_id','task_id']
        -- What failed and what happens next (#633): a closed word for what
        -- failed, the exception's category, the task, message and attempt,
        -- a closed provider reason or HTTP status, and whether it retries.
        WHEN 'failure' THEN ARRAY['failure','failure_kind','task_id','task_type','message_id','version',
            'attempt','attempt_limit','retry_seconds','status','reason','count','outcome','command']
        -- An operational incident that ended (#633): the incident, its kind,
        -- the entry that opened it, how long it lasted and how often it was seen.
        WHEN 'recovery' THEN ARRAY['incident_id','incident_kind','log_id','elapsed_seconds','count']
        -- A refused Admin input (#1403): its page or command, server-owned
        -- form and field names, error codes and the reason, never what was
        -- submitted (audit.refusal_context).
        WHEN 'refusal' THEN ARRAY['route','command','method','status','form','fields','codes',
            'reason','exception_class','expected','actual','unexpected_count','mode','capped']
        ELSE NULL END;
    IF allowed IS NULL OR jsonb_typeof(payload) IS DISTINCT FROM 'object' THEN RETURN false; END IF;
    IF schema_name IN ('member_source','boundary') AND NOT payload OPERATOR(pg_catalog.?&) allowed THEN RETURN false; END IF;
    -- A refusal always says why and names exactly one of its page and its
    -- command; an exception class and an unexpected-field count belong
    -- only to their own reasons.
    IF schema_name='refusal' AND (NOT payload OPERATOR(pg_catalog.?) 'reason'
        OR (payload OPERATOR(pg_catalog.?) 'route')=(payload OPERATOR(pg_catalog.?) 'command')
        OR (payload OPERATOR(pg_catalog.?) 'exception_class' AND payload->>'reason' IS DISTINCT FROM 'unclassified')
        OR (payload OPERATOR(pg_catalog.?) 'unexpected_count' AND payload->>'reason' IS DISTINCT FROM 'unexpected_fields')) THEN
        RETURN false;
    END IF;
    FOR key,value IN SELECT * FROM jsonb_each(payload) LOOP
        IF NOT key=ANY(allowed) THEN RETURN false; END IF;
        text_value=value#>>'{}';
        -- A refused Admin input (#1403), checked by its own rules: these keys
        -- mean something else in the other schemas. Identifiers share one
        -- shape (Python holds their closed sets); expected and actual are
        -- setting values such as zone names, never an address.
        IF schema_name='refusal' THEN
            IF key IN ('route','method','form','reason','exception_class') THEN
                IF jsonb_typeof(value)<>'string' OR text_value!~'^[a-z][a-z0-9_:-]{0,63}$' THEN RETURN false; END IF;
            ELSIF key='command' THEN
                IF jsonb_typeof(value)<>'string' OR length(text_value)>64
                   OR text_value!~'^[a-z][a-z-]*( [a-z][a-z-]*){0,3}$' THEN RETURN false; END IF;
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
        ELSIF key='outcome' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('started','succeeded','denied','failed','retry','cancelled','changed') THEN RETURN false; END IF;
        ELSIF key='reason' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('no_deliverable_recipient',
                'smtp_transient','smtp_unavailable','smtp_permanent','smtp_systemic','smtp_delivery_unknown',
                'preparation_failed','slack_not_sent','slack_delivery_unknown') THEN RETURN false; END IF;
        -- What failed (#633): a closed word (audit.schemas.FAILURES).
        ELSIF key='failure' THEN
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
                'retry_refusal') THEN RETURN false; END IF;
        -- An Admin command-line command (#617): its catalog name, lower-case
        -- words such as 'export create' (Python checks the catalog itself).
        ELSIF key='command' THEN
            IF jsonb_typeof(value)<>'string' OR length(text_value)>64
               OR text_value!~'^[a-z][a-z-]*( [a-z][a-z-]*){0,3}$' THEN RETURN false; END IF;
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
        ELSIF key IN ('ministry_duids','previous_ministry_duids','added_ministry_duids','removed_ministry_duids') THEN
            IF jsonb_typeof(value)<>'array' THEN RETURN false; END IF;
            previous_ministry:=0;
            FOR ministry IN SELECT * FROM jsonb_array_elements(value) LOOP
                IF jsonb_typeof(ministry)<>'number' OR ministry#>>'{}'!~'^[0-9]{1,10}$'
                THEN RETURN false; END IF;
                IF (ministry#>>'{}')::bigint NOT BETWEEN previous_ministry+1 AND 2147483647
                THEN RETURN false; END IF;
                previous_ministry:=(ministry#>>'{}')::bigint;
            END LOOP;
        ELSIF key='method' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('GET','HEAD','POST') THEN RETURN false; END IF;
        -- Work stopped by a time limit (#293): the task type and the limit.
        ELSIF key='task_type' THEN
            IF jsonb_typeof(value)<>'string' OR text_value!~'^[a-z][a-z0-9_]{0,63}$' THEN RETURN false; END IF;
        ELSIF key='what' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('read_guard','lease','retention_budget','drive_copy_budget',
                'drive_retry_budget','drive_request','drive_probe_wait',
                'statement_timeout','lock_timeout','transaction_timeout','mail_helper','source_helper','provider_check',
                'renewal_drain','control_lock','web_drain','web_heartbeat','configuration_activation','web_probe','source_load_budget',
                'archive_check','digest_chart') THEN RETURN false; END IF;
        ELSIF key='helper' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('readiness_delivery_worker','readiness_notification_worker',
                'family_delivery_worker','digest_delivery_worker','weekly_delivery_worker','operational_mail_worker',
                'operational_slack_worker','security_mail_worker','provider_check_worker','parishsoft_http_worker',
                'archive_check_worker','chart_render_worker') THEN RETURN false; END IF;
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
        ELSIF key LIKE '%\_id' ESCAPE '\' THEN
            IF jsonb_typeof(value)<>'string' OR text_value!~'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN RETURN false; END IF;
        ELSIF key LIKE '%\_fingerprint' ESCAPE '\' THEN
            IF jsonb_typeof(value)<>'string' OR text_value!~'^[0-9a-f]{64}$' THEN RETURN false; END IF;
        ELSIF key IN ('retryable','search_used','exact_code_used','ministry_operational','directory_response_columns','automatic') THEN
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
                'submissions','submissions_desc') THEN RETURN false; END IF;
        -- How campaign mail can reach the listed Families (#388 L1).
        ELSIF key='directory_reach' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('any','email','mail','neither') THEN RETURN false; END IF;
        ELSE
            IF jsonb_typeof(value)<>'number' OR text_value!~'^[0-9]{1,19}$' THEN RETURN false; END IF;
            IF text_value::numeric>9223372036854775807 THEN RETURN false; END IF;
            IF key='status' AND text_value::numeric NOT BETWEEN 100 AND 599 THEN RETURN false; END IF;
        END IF;
    END LOOP;
    RETURN true;
END $_$;

DO $check$
DECLARE pinned text[] := ARRAY['search_path=pg_catalog, public, pg_temp'];
BEGIN
    -- The match table, its functions and the grant trigger are gone.
    IF to_regclass('public.stewardship_address_match') IS NOT NULL
       OR to_regprocedure('public.stewardship_address_match_guard_v1()') IS NOT NULL
       OR to_regprocedure('public.stewardship_address_match_mutable_v1()') IS NOT NULL
       OR to_regprocedure('public.stewardship_address_in_use_v1(text,uuid)') IS NOT NULL
       OR to_regprocedure('public.stewardship_grant_match_v1()') IS NOT NULL
       OR EXISTS (SELECT 1 FROM pg_trigger t
           WHERE t.tgrelid='public.stewardship_policy_security_event'::regclass
             AND t.tgname='stewardship_grant_match_v1') THEN
        RAISE EXCEPTION 'Migration 0206: the verified-address match schema is still installed';
    END IF;
    -- The security event has no match column or constraint and needs its
    -- activation again; portal users have no sign-in address column.
    IF EXISTS (SELECT 1 FROM pg_attribute
        WHERE attrelid='public.stewardship_policy_security_event'::regclass
          AND attname IN ('address_match_id','account_email','replaced_account_email',
                          'replaced_login_at')
          AND NOT attisdropped)
       OR NOT EXISTS (SELECT 1 FROM pg_attribute
        WHERE attrelid='public.stewardship_policy_security_event'::regclass
          AND attname='activation_id' AND attnotnull AND NOT attisdropped)
       OR EXISTS (SELECT 1 FROM pg_constraint
        WHERE conrelid='public.stewardship_policy_security_event'::regclass
          AND conname IN ('policy_security_event_account','policy_security_event_replaced',
                          'policy_security_event_source',
                          'stewardship_policy_security_event_address_match_id_key'))
       OR EXISTS (SELECT 1 FROM pg_attribute
        WHERE attrelid='public.stewardship_portal_user'::regclass
          AND attname='sign_in_email' AND NOT attisdropped) THEN
        RAISE EXCEPTION 'Migration 0206: a verified-address column or constraint is still installed';
    END IF;
    -- The four replaced functions: invokers with exactly the pinned
    -- search_path (CREATE OR REPLACE drops a SET clause the new text leaves
    -- out), each body without the retired names and with what it keeps.
    IF (SELECT count(*) FROM pg_proc p
        WHERE p.proconfig=pinned AND NOT p.prosecdef
          AND ((p.oid=to_regprocedure('public.stewardship_security_content_v2(uuid,text,uuid)')
                AND p.provolatile='s'
                AND strpos(p.prosrc,'address_matched')=0
                AND strpos(p.prosrc,'account_email')=0
                AND strpos(p.prosrc,'WHEN ''backup_key_replaced'' THEN')>0)
            OR (p.oid=to_regprocedure('public.stewardship_portal_user_insert_v1()')
                AND strpos(p.prosrc,'sign_in_email')=0
                AND strpos(p.prosrc,'btrim(NEW.email)=''''')>0)
            OR (p.oid=to_regprocedure('public.stewardship_portal_user_mutable_v1()')
                AND strpos(p.prosrc,'sign_in_email')=0
                AND strpos(p.prosrc,'stewardship_address_match')=0
                AND strpos(p.prosrc,'IS DISTINCT FROM (OLD."email", OLD."hosted_domain", OLD."verified_at")')>0)
            OR (p.oid=to_regprocedure('public.stewardship_safe_context_v1(text,jsonb)')
                AND p.provolatile='i'
                AND strpos(p.prosrc,'address_check')=0
                AND strpos(p.prosrc,'match_id')=0
                AND strpos(p.prosrc,'''organizations_unknown'']')>0)))<>4 THEN
        RAISE EXCEPTION 'Migration 0206: a replaced function is not installed as declared';
    END IF;
    -- The safe context now refuses the retired keys and still admits the
    -- rest.
    IF public.stewardship_safe_context_v1('action', '{"address_check": "declined"}'::jsonb)
       OR public.stewardship_safe_context_v1('action',
           '{"match_id": "0b4a4f6e-3c55-4c5e-9d0e-7f1b2a3c4d5e"}'::jsonb)
       OR NOT public.stewardship_safe_context_v1('action',
           '{"organization": 1234, "outcome": "succeeded", "automatic": true}'::jsonb)
       OR NOT public.stewardship_safe_context_v1('action',
           '{"void_reason": "reload", "task_state": "failed"}'::jsonb)
       OR NOT public.stewardship_safe_context_v1('refusal',
           '{"route": "admin:home", "reason": "denied"}'::jsonb) THEN
        RAISE EXCEPTION 'Migration 0206: stewardship_safe_context_v1 does not check keys as declared';
    END IF;
    IF current_setting('stewardship.migration_0206_acl', true) IS DISTINCT FROM (
           SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default'), ';' ORDER BY p.proname)
           FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
           WHERE n.nspname='public'
             AND p.proname IN ('stewardship_safe_context_v1','stewardship_security_content_v2',
                               'stewardship_portal_user_insert_v1',
                               'stewardship_portal_user_mutable_v1')) THEN
        RAISE EXCEPTION 'Migration 0206: a replaced function lost or changed its grants';
    END IF;
END
$check$;
