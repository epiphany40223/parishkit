-- Frozen forward migration file 0248 (the repository-wide file sequence,
-- number assigned centrally): record a Family's submit that ended in an
-- internal error, and open an operational incident for it (#3317;
-- background-processing spec, "A Family's submit that failed"). This file is
-- installed by its Django migration in the jobs app and must never change
-- once released; tests/stewardship/test_schema_migration_files.py pins its
-- digest and checks its copies of the replaced baseline functions. Reversing
-- needs its own forward migration.
--
-- Web writes one CRITICAL family_submit_failed entry after the failed
-- submit's own transaction has rolled back. The operational collector takes
-- it in like every CRITICAL entry and opens the new incident kind.
--
-- Objects:
--   operational_event_safe                   + family_submit_failed
--   ops_incident_kind                        + family_submit_failed
--   stewardship_safe_context_v1              the family_submit context schema,
--     and the failure word submit_health_check (the collector's check)
--   stewardship_operational_log_writer_v1    web may write that one entry
--   stewardship_ops_log_receipt_binding_v1   the entry opens its own kind
--   stewardship_ops_content_v2               the alert's title, what to do,
--     and what its end means (0202's body; jobs/operational_content.py)
--   stewardship_current_submit_failures_v1   new: which failures are current
--
-- The new function is the one rule for which failures are current. System
-- health and the once-per-Family check (web) and the operational collection
-- that ends the incident (the general worker) all read it. The worker login
-- may not read the log's context, so the function is SECURITY DEFINER with a
-- fixed search_path and returns only each failure's Family, mode and time;
-- EXECUTE comes from database-grants (runtime_grants.runtime_functions) for
-- those two logins alone, never PUBLIC.
--
-- CREATE OR REPLACE keeps each function's owner, grants, rights and trigger
-- binding; the binding function states its SECURITY DEFINER itself. The
-- closing DO block refuses to commit unless all of it is installed and
-- nothing else about the functions changed.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- Each function's owner, grants, rights and settings before the replacement,
-- compared in the DO block. A transaction-local setting holds them: the
-- migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0248_acl', (
    SELECT string_agg(p.proname||'='||p.proowner::regrole::text||'='
            ||coalesce(p.proacl::text,'default')||'='||p.prosecdef::text||'='||p.provolatile::text
            ||'='||coalesce(p.proconfig::text,''), ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN (
        'stewardship_safe_context_v1','stewardship_operational_log_writer_v1',
        'stewardship_ops_log_receipt_binding_v1','stewardship_ops_content_v2')), true);

-- The full event list: 0213's plus the new name.
ALTER TABLE public.stewardship_operational_log DROP CONSTRAINT operational_event_safe;
ALTER TABLE public.stewardship_operational_log ADD CONSTRAINT operational_event_safe CHECK (event IN (
        'configuration_rejected','configuration_digest_mismatch','startup_rejected',
        'startup_validated','request_completed','report_audit_failed','report_shaping_failed',
        'task_started','task_completed',
        'task_failed','fact_drift','unstructured_log_suppressed','authentication_limits_weakened',
        'installer_request_failed','source_refresh_invalid','source_member_unusable',
        'source_ministry_name_repaired','source_retention_skipped',
        'source_tenant_mismatch','source_destructive_change',
        'source_refresh_held','source_credential_failed','source_provider_failed',
        'mail_provider_failed',
        'due_work_lag',
        'credential_handoff_key_mismatch','setup_credential_staged','delivery_unknown',
        'setup_credential_scrubbed','campaign_boundary_lag','production_cleanup_failed',
        'authentication_health_observation_failed',
        'task_timed_out','helper_timed_out','work_budget_reached','task_lease_lost',
        'family_engagement_failed','service_status_failed','incident_recovered',
        'startup_waiting','startup_wait_ended','debug_logging_enabled',
        'refresh_lead_window_conflict','web_unhealthy',
        'go_live_refresh_held','go_live_step_refused','go_live_sequencing_stopped',
        'admin_command_failed','debug_logging_switched_off',
        'retry_refusal_unrecorded','admin_input_refused','consumer_readmission',
        'backup_key_unusable','family_submit_failed'));

-- The incident kinds: 0019's plus the new one (operational_incidents.sql).
ALTER TABLE public.stewardship_ops_incident DROP CONSTRAINT ops_incident_kind;
ALTER TABLE "stewardship_ops_incident" ADD CONSTRAINT "ops_incident_kind" CHECK ("kind"::text = ANY(ARRAY[('database_unavailable'::varchar)::text, ('storage_integrity'::varchar)::text, ('task_failed'::varchar)::text, ('system_failure'::varchar)::text, ('source_refresh_failed'::varchar)::text, ('source_stale'::varchar)::text, ('source_tenant_mismatch'::varchar)::text, ('source_destructive_change'::varchar)::text, ('mail_provider_unavailable'::varchar)::text, ('scheduler_lag'::varchar)::text, ('worker_unavailable'::varchar)::text, ('admin_abuse'::varchar)::text, ('family_abuse'::varchar)::text, ('limiter_unavailable'::varchar)::text, ('limiter_state_lost'::varchar)::text, ('publication_ambiguous'::varchar)::text, ('production_cleanup_failed'::varchar)::text, ('backup_rpo_breach'::varchar)::text, ('backup_offsite_failed'::varchar)::text, ('backup_key_changed'::varchar)::text, ('source_retention_failing'::varchar)::text, ('purge_inconsistency'::varchar)::text, ('purge_cleanup_failed'::varchar)::text, ('automation_approved'::varchar)::text, ('automation_irreversible'::varchar)::text, ('automation_policy_change'::varchar)::text, ('automation_refused'::varchar)::text, ('web_unhealthy'::varchar)::text, ('family_submit_failed'::varchar)::text]));

-- The baseline bodies (schema/functions.sql, schema/operational_incidents.sql).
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
        -- a closed provider reason or HTTP status, and whether it retries;
        -- a pk-admin command, and a generic verb's page (#2892); and, for a
        -- shifted ParishSoft read, the check that found it, the collection
        -- it was reading and, for a dangling reference, the record it names
        -- (#2911).
        WHEN 'failure' THEN ARRAY['failure','failure_kind','task_id','task_type','message_id','version',
            'shift','collection','record_kind','record',
            'attempt','attempt_limit','retry_seconds','status','reason','count','outcome','command','page']
        -- An operational incident that ended (#633): the incident, its kind,
        -- the entry that opened it, how long it lasted and how often it was seen.
        WHEN 'recovery' THEN ARRAY['incident_id','incident_kind','log_id','elapsed_seconds','count']
        -- A refused Admin input (#1403): its page or command, server-owned
        -- form and field names, error codes and the reason, never what was
        -- submitted (audit.refusal_context).
        WHEN 'refusal' THEN ARRAY['route','command','page','method','status','form','fields','codes',
            'reason','exception_class','expected','actual','unexpected_count','mode','capped']
        -- A Family's submit that ended in an internal error (#3317): the
        -- route, the error's category, class and SQLSTATE, the Family DUID
        -- and the mode; never an answer, a name or the database's message.
        WHEN 'family_submit' THEN ARRAY['route','failure_kind','error_class','sqlstate','family_duid','mode']
        ELSE NULL END;
    IF allowed IS NULL OR jsonb_typeof(payload) IS DISTINCT FROM 'object' THEN RETURN false; END IF;
    IF schema_name IN ('member_source','boundary') AND NOT payload OPERATOR(pg_catalog.?&) allowed THEN RETURN false; END IF;
    IF schema_name='family_submit' AND NOT payload OPERATOR(pg_catalog.?&) ARRAY['route','failure_kind','family_duid','mode'] THEN RETURN false; END IF;
    -- A refusal always says why and names exactly one of its page and its
    -- command; an exception class and an unexpected-field count belong
    -- only to their own reasons.
    IF schema_name='refusal' AND (NOT payload OPERATOR(pg_catalog.?) 'reason'
        OR (payload OPERATOR(pg_catalog.?) 'route')=(payload OPERATOR(pg_catalog.?) 'command')
        OR (payload OPERATOR(pg_catalog.?) 'exception_class' AND payload->>'reason' IS DISTINCT FROM 'unclassified')
        OR (payload OPERATOR(pg_catalog.?) 'unexpected_count' AND payload->>'reason' IS DISTINCT FROM 'unexpected_fields')) THEN
        RETURN false;
    END IF;
    -- A page (#2892) belongs only to a generic verb's command, never to
    -- a route's refusal or a catalog command's entry.
    IF schema_name IN ('failure','refusal') AND payload OPERATOR(pg_catalog.?) 'page'
       AND coalesce(payload->>'command','') NOT IN ('pages','get','post','help') THEN
        RETURN false;
    END IF;
    -- A shifted read's check and collection (#2911) belong only to the
    -- shifted_scan failure.
    IF schema_name='failure' AND (payload OPERATOR(pg_catalog.?) 'shift' OR payload OPERATOR(pg_catalog.?) 'collection')
       AND payload->>'failure' IS DISTINCT FROM 'shifted_scan' THEN
        RETURN false;
    END IF;
    -- The record a dangling reference names (#2911), its kind and numeric
    -- ParishSoft ID, belong only to that check, and always together.
    IF schema_name='failure' AND (payload OPERATOR(pg_catalog.?) 'record_kind' OR payload OPERATOR(pg_catalog.?) 'record')
       AND (payload->>'shift' IS DISTINCT FROM 'dangling_reference'
            OR NOT payload OPERATOR(pg_catalog.?&) ARRAY['record_kind','record']) THEN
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
        -- A failed Family submit's own keys (#3317); error_class is a dotted
        -- Python class name (observability.class_name_of). Its other keys
        -- are checked with every other schema's, below.
        ELSIF schema_name='family_submit' AND key IN ('route','error_class','sqlstate','mode') THEN
            IF jsonb_typeof(value)<>'string' OR text_value!~(CASE key
                WHEN 'route' THEN '^family:submit$'
                WHEN 'error_class' THEN '^[A-Za-z_][A-Za-z0-9_.<>]{0,199}$'
                WHEN 'sqlstate' THEN '^[0-9A-Z]{5}$'
                ELSE '^(testing|production)$' END) THEN RETURN false; END IF;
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
                'retry_refusal','report_facts','submit_health_check') THEN RETURN false; END IF;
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
        -- A generic verb's page (#2892), as in a refusal; an action's
        -- page is a page number, the integer branch below.
        ELSIF key='page' AND schema_name='failure' THEN
            IF jsonb_typeof(value)<>'string' OR text_value!~'^[a-z][a-z0-9_]{0,63}$' THEN RETURN false; END IF;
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
                'archive_check','digest_chart','origin_check','backup_dump') THEN RETURN false; END IF;
        ELSIF key='helper' THEN
            IF jsonb_typeof(value)<>'string' OR text_value NOT IN ('readiness_delivery_worker','readiness_notification_worker',
                'family_delivery_worker','digest_delivery_worker','weekly_delivery_worker','operational_mail_worker',
                'operational_slack_worker','security_mail_worker','provider_check_worker','parishsoft_http_worker',
                'archive_check_worker','chart_render_worker','origin_check_worker') THEN RETURN false; END IF;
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
                'submissions','submissions_desc','envelope','envelope_desc',
                'deliverable','deliverable_desc','responded','responded_desc') THEN RETURN false; END IF;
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

CREATE OR REPLACE FUNCTION public.stewardship_operational_log_writer_v1() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    -- Each runtime login that writes directly may record only the entries
    -- its own code writes (#293 for mail dispatch and backup, #389 L2 for
    -- web, worker and scheduler, #235 for the off-site uploader): a closed
    -- (schema, event, level) list, no actor to impersonate, and the
    -- database's own time. The one exception
    -- is web's refused Admin input (#1403), which must name the signed-in
    -- user it refused, so no anonymous refusal is kept; every other entry
    -- names none. That actor is a bare id web supplies and is taken on
    -- trust, as on every audit record web writes: a compromised web login
    -- could name another user here. Web writes one CRITICAL entry, which
    -- pages and opens an incident: a Family's submit that failed (#3317).
    -- The schema owner, and so every SECURITY DEFINER writer, is not limited
    -- here; no other login holds INSERT.
    IF pg_has_role(current_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE') THEN
        RETURN NEW;
    END IF;
    IF (NEW.actor_id IS NOT NULL)<>(NEW.event='admin_input_refused') OR NOT (
        -- Work stopped by a time limit, from any runtime login. The
        -- off-site uploader's login (#235) is created by the release that
        -- adds the uploader; until then no session has its name.
        (current_user IN ('pk_stewardship_web','pk_stewardship_worker',
                'pk_stewardship_scheduler','pk_stewardship_mail_dispatch',
                'pk_stewardship_backup_worker','pk_stewardship_backup_uploader')
         AND NEW.schema='timeout'
         AND NEW.event IN ('task_timed_out','helper_timed_out',
                'work_budget_reached','task_lease_lost')
         AND NEW.level IN ('INFO','WARNING','ERROR'))
        -- Web: an unusable source Member on a Family form, a Family
        -- engagement record that could not be written, an Admin
        -- command-line command that failed unexpectedly (#617), a refused
        -- Admin input (#1403) and a Family's submit that ended in an
        -- internal error (#3317), CRITICAL so an Administrator learns of it.
        OR (current_user='pk_stewardship_web' AND (
            (NEW.schema,NEW.event,NEW.level) IN (
                ('member_source','source_member_unusable','WARNING'),
                ('failure','family_engagement_failed','ERROR'),
                ('failure','admin_command_failed','ERROR'),
                ('refusal','admin_input_refused','INFO'),
                ('refusal','admin_input_refused','WARNING'),
                ('family_submit','family_submit_failed','CRITICAL'))))
        -- Worker: source refresh, setup load and finalize failures; source
        -- retention; operational collection; fact verification and export
        -- cleanup failures.
        OR (current_user='pk_stewardship_worker' AND (
            (NEW.schema='failure'
             AND NEW.event IN ('source_tenant_mismatch','source_destructive_change',
                    'source_provider_failed','source_refresh_invalid',
                    'source_refresh_held','source_credential_failed')
             AND NEW.level IN ('INFO','WARNING','CRITICAL'))
            OR (NEW.schema,NEW.event,NEW.level) IN (
                ('failure','source_retention_skipped','ERROR'),
                ('failure','task_failed','ERROR'),
                ('failure','task_failed','CRITICAL'),
                ('member_source','source_member_unusable','WARNING'),
                ('exception','configuration_digest_mismatch','WARNING'),
                ('task','fact_drift','CRITICAL'))))
        -- Scheduler: a held slot production, boundary lag, due-work lag
        -- (whose health trigger runs as the scheduler) and the web health
        -- alert (#787's trigger, which also runs as the scheduler).
        OR (current_user='pk_stewardship_scheduler' AND (
            (NEW.schema,NEW.event,NEW.level) IN (
                ('schedule','source_refresh_held','INFO'),
                ('due_work','campaign_boundary_lag','WARNING'),
                ('due_work','due_work_lag','CRITICAL'),
                ('failure','web_unhealthy','CRITICAL'))))
        -- Mail dispatch: an address follow-up's permanent refusal that
        -- could not be set aside (#1201), CRITICAL so an Administrator sees
        -- it.
        OR (current_user='pk_stewardship_mail_dispatch' AND
            (NEW.schema,NEW.event,NEW.level) IN (
                ('failure','retry_refusal_unrecorded','CRITICAL')))
        -- Backup: a backup refused because no usable backup encryption key
        -- is installed (#2548), CRITICAL so an incident opens at once.
        OR (current_user='pk_stewardship_backup_worker' AND
            (NEW.schema,NEW.event,NEW.level) IN (
                ('failure','backup_key_unusable','CRITICAL')))) THEN
        RAISE EXCEPTION 'This login may not record this operational entry'
            USING ERRCODE = '42501';
    END IF;
    NEW.created_at := statement_timestamp();
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.stewardship_ops_log_receipt_binding_v1()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.stewardship_task_run r
        JOIN public.stewardship_operational_log l ON l.id=NEW.log_id
        JOIN public.stewardship_ops_incident i ON i.id=NEW.incident_id
        WHERE r.id=NEW.run_id AND r.task_type='operational_collect'
        AND r.state='running' AND r.fence=NEW.fence AND r.worker_id=NEW.worker_id
        AND r.lease_expires_at>clock_timestamp()
        AND l.level='CRITICAL' AND l.correlation_id=NEW.correlation_id
        AND i.version=NEW.incident_version AND i.level='CRITICAL' AND i.resolved_at IS NULL
        AND i.correlation_id=NEW.correlation_id AND i.kind=CASE l.event
            WHEN 'task_failed' THEN 'task_failed'
            WHEN 'fact_drift' THEN 'storage_integrity'
            WHEN 'source_refresh_invalid' THEN 'source_refresh_failed'
            WHEN 'source_tenant_mismatch' THEN 'source_tenant_mismatch'
            WHEN 'source_destructive_change' THEN 'source_destructive_change'
            WHEN 'source_refresh_held' THEN 'source_refresh_failed'
            WHEN 'source_credential_failed' THEN 'source_refresh_failed'
            WHEN 'source_provider_failed' THEN 'source_refresh_failed'
            WHEN 'mail_provider_failed' THEN 'mail_provider_unavailable'
            WHEN 'campaign_boundary_lag' THEN 'scheduler_lag'
            WHEN 'due_work_lag' THEN 'scheduler_lag'
            WHEN 'production_cleanup_failed' THEN 'production_cleanup_failed'
            WHEN 'web_unhealthy' THEN 'web_unhealthy'
            WHEN 'family_submit_failed' THEN 'family_submit_failed'
            ELSE 'system_failure' END
    ) THEN
        RAISE EXCEPTION 'Critical log intake requires exact current ownership' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;

-- 0202's body with the new kind's title and instructions.
CREATE OR REPLACE FUNCTION public.stewardship_ops_content_v2(notice uuid, deployment_mode text,
    configuration uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE n stewardship_ops_notice%ROWTYPE; kind text; title text; status text;
    instruction text; labels text[]; vals text[]; body text; html text; i integer;
BEGIN
    IF deployment_mode IS NULL OR deployment_mode NOT IN ('testing','production') THEN
      RAISE EXCEPTION 'Operational mode is invalid' USING ERRCODE='23514'; END IF;
    SELECT * INTO STRICT n FROM stewardship_ops_notice WHERE id=notice;
    SELECT incident.kind INTO STRICT kind FROM stewardship_ops_incident incident WHERE id=n.incident_id;
    title:=CASE kind
      WHEN 'database_unavailable' THEN 'Database unavailable'
      WHEN 'storage_integrity' THEN 'Storage integrity requires attention'
      WHEN 'task_failed' THEN 'Background task failed'
      WHEN 'system_failure' THEN 'System operation requires attention'
      WHEN 'source_refresh_failed' THEN 'Parish data refresh failed'
      WHEN 'source_stale' THEN 'Parish data refresh is overdue'
      WHEN 'source_tenant_mismatch' THEN 'Parish data organization mismatch'
      WHEN 'source_destructive_change' THEN 'Unexpected parish data loss'
      WHEN 'mail_provider_unavailable' THEN 'Email provider unavailable'
      WHEN 'scheduler_lag' THEN 'Scheduled work is overdue'
      WHEN 'worker_unavailable' THEN 'Background worker unavailable'
      WHEN 'admin_abuse' THEN 'Sustained administration login abuse'
      WHEN 'family_abuse' THEN 'Sustained Family sign-in abuse'
      WHEN 'limiter_unavailable' THEN 'Login rate limiter unavailable'
      WHEN 'limiter_state_lost' THEN 'Login rate limiter state was lost'
      WHEN 'publication_ambiguous' THEN 'Parish data publication is uncertain'
      WHEN 'production_cleanup_failed' THEN 'Campaign preparation cleanup failed'
      WHEN 'backup_rpo_breach' THEN 'Required backup is overdue'
      WHEN 'backup_offsite_failed' THEN 'Off-site backup copy failed'
      WHEN 'backup_key_changed' THEN 'Backup encryption key changed'
      WHEN 'source_retention_failing' THEN 'Parish data cleanup keeps failing'
      WHEN 'purge_inconsistency' THEN 'Campaign purge is inconsistent'
      WHEN 'purge_cleanup_failed' THEN 'Campaign purge cleanup failed'
      WHEN 'automation_approved' THEN 'An automation session was approved'
      WHEN 'automation_irreversible' THEN 'An automation session took an irreversible action'
      WHEN 'automation_policy_change' THEN 'An automation session changed user access, integration keys or notification settings'
      WHEN 'automation_refused' THEN 'An automation session was refused'
      WHEN 'web_unhealthy' THEN 'Web server is not responding'
      WHEN 'family_submit_failed' THEN 'A Family could not submit their response'
    END;
    IF title IS NULL THEN RAISE EXCEPTION 'Operational kind is invalid' USING ERRCODE='23514'; END IF;
    status:=CASE n.phase WHEN 'resolved' THEN 'RESOLVED' ELSE n.level END;
    instruction:=CASE WHEN n.phase='resolved' AND kind='backup_key_changed'
      THEN 'The backup encryption key change is no longer recent. If you have not already, ask the server operator to confirm that each kept copy of the private key opens a new backup, as the backup runbook describes.'
      WHEN n.phase='resolved' AND kind IN ('automation_approved','automation_irreversible',
        'automation_policy_change','automation_refused')
      THEN 'No further automation events of this kind in the last hour. Review the automation notices on the Admin dashboard if you have not already.'
      WHEN n.phase='resolved' AND kind='family_submit_failed'
      THEN 'The failure is no longer current: each Family has submitted since, or an Administrator acknowledged the problem, or a day has passed. If a Family still has not submitted, contact them.'
      WHEN n.phase='resolved'
      THEN 'This condition has recovered. Review the operational log if follow-up is needed.'
      WHEN kind='backup_key_changed' THEN 'A backup in the last two days was sealed to a different encryption key than the backup before it. Unless the server operator installed a new key on purpose, new backups may not open with the kept private key. Ask the operator to open the newest backup with each kept copy of the private key, as the backup runbook describes.'
      WHEN kind IN ('automation_approved','automation_irreversible',
        'automation_policy_change','automation_refused')
      THEN 'Review the automation notices on the Admin dashboard. They name the automation session and what it did.'
      WHEN kind='source_retention_failing' THEN 'Removing old ParishSoft copies was skipped by the last three refreshes, or kept stopping at its time or lock limits with old copies left, so the database keeps growing. Refreshes still work. Ask the server operator to check the System log and the worker log for the cause.'
      WHEN kind='web_unhealthy' THEN 'The web server has not answered three health checks in a row, a minute apart, so the Admin and Family portals may not be loading. Docker restarts web only if it stops running. Ask the server operator to restart web from the Compose directory of the deployment (docker compose ... restart web) and to check its log.'
      WHEN kind='family_submit_failed' THEN 'A Family pressed Submit and the system failed, so their response was not saved, and trying again may not help. Open System health, which names the Family. Check the latest review decisions on their requests, then report the problem to the server operator with the Family DUID and the time.'
      ELSE 'Administrator attention is required. Review the operational log for details.' END;
    labels:=ARRAY['Status','Notification','Deployment mode','First observed',
      'Latest observation','Occurrences','Incident reference'];
    vals:=ARRAY[status,n.phase,initcap(deployment_mode),
      stewardship_alert_time_v1(n.first_seen,configuration),
      stewardship_alert_time_v1(n.observed_at,configuration),
      to_char(n.occurrences,'FM9,999,999,999,999,999,999'),n.incident_id::text];
    body:=title||E'\n\n'||instruction||E'\n\n';
    html:='<h2>'||title||'</h2><p>'||instruction||'</p><dl>';
    FOR i IN 1..array_length(labels,1) LOOP
      body:=body||CASE WHEN i>1 THEN E'\n' ELSE '' END||labels[i]||': '||vals[i];
      html:=html||'<dt>'||labels[i]||'</dt><dd>'||vals[i]||'</dd>';
    END LOOP;
    RETURN jsonb_build_object('subject','['||upper(deployment_mode)||'] '||status||': '||title,
      'html',html||'</dl>','text',body);
END $$;

-- The failed Family submits that are still a problem: inside the window (the
-- critical-problems banner's), not acknowledged, with no response of that
-- Family, in the same mode, accepted since, and not of an incident that has
-- ended. The last keeps a settled Testing failure settled when go-live removes
-- the test response that settled it.
CREATE FUNCTION public.stewardship_current_submit_failures_v1(window_seconds integer)
RETURNS TABLE(family_duid integer, mode text, created_at timestamp with time zone)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF session_user NOT IN ('pk_stewardship_web','pk_stewardship_worker') AND NOT pg_has_role(session_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE') THEN
        RAISE EXCEPTION 'Only the web and worker logins read the current submit failures' USING ERRCODE='42501';
    END IF;
    RETURN QUERY
    SELECT (l.context->>'family_duid')::integer,l.context->>'mode',l.created_at
    FROM public.stewardship_operational_log l
    WHERE l.level='CRITICAL' AND l.event='family_submit_failed'
      AND l.created_at>=statement_timestamp()-make_interval(secs=>window_seconds)
      AND NOT EXISTS(SELECT 1 FROM public.stewardship_critical_event_ack a WHERE a.log_id=l.id)
      AND NOT EXISTS(SELECT 1 FROM public.stewardship_submission s
          JOIN public.stewardship_family_campaign f ON f.id=s.family_id
          WHERE f.family_duid=(l.context->>'family_duid')::integer
            AND s.mode=CASE l.context->>'mode' WHEN 'testing' THEN 'test' ELSE 'live' END
            AND s.created_at>l.created_at)
      AND NOT EXISTS(SELECT 1 FROM public.stewardship_ops_log_receipt r
          JOIN public.stewardship_ops_incident i ON i.id=r.incident_id
          WHERE r.log_id=l.id AND i.resolved_at IS NOT NULL);
END $$;
-- Stated again on its own, as every definer is (0023).
ALTER FUNCTION public.stewardship_current_submit_failures_v1(integer) SECURITY DEFINER;
REVOKE ALL ON FUNCTION public.stewardship_current_submit_failures_v1(integer) FROM PUBLIC;

-- Refuse to commit unless all of it is installed as declared. It reads only
-- the catalog.
DO $check$
DECLARE events text; kinds text; missing text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO events FROM pg_constraint
     WHERE conrelid='public.stewardship_operational_log'::regclass
       AND conname='operational_event_safe' AND contype='c' AND convalidated;
    SELECT pg_get_constraintdef(oid) INTO kinds FROM pg_constraint
     WHERE conrelid='public.stewardship_ops_incident'::regclass
       AND conname='ops_incident_kind' AND contype='c' AND convalidated;
    IF events IS NULL OR kinds IS NULL THEN
        RAISE EXCEPTION 'Migration 0248: a replaced check is not installed and validated';
    END IF;
    SELECT string_agg(name, ', ') INTO missing
      FROM unnest(ARRAY[
        'configuration_rejected','configuration_digest_mismatch','startup_rejected',
        'startup_validated','request_completed','report_audit_failed','report_shaping_failed',
        'task_started','task_completed',
        'task_failed','fact_drift','unstructured_log_suppressed','authentication_limits_weakened',
        'installer_request_failed','source_refresh_invalid','source_member_unusable',
        'source_ministry_name_repaired','source_retention_skipped',
        'source_tenant_mismatch','source_destructive_change',
        'source_refresh_held','source_credential_failed','source_provider_failed',
        'mail_provider_failed',
        'due_work_lag',
        'credential_handoff_key_mismatch','setup_credential_staged','delivery_unknown',
        'setup_credential_scrubbed','campaign_boundary_lag','production_cleanup_failed',
        'authentication_health_observation_failed',
        'task_timed_out','helper_timed_out','work_budget_reached','task_lease_lost',
        'family_engagement_failed','service_status_failed','incident_recovered',
        'startup_waiting','startup_wait_ended','debug_logging_enabled',
        'refresh_lead_window_conflict','web_unhealthy',
        'go_live_refresh_held','go_live_step_refused','go_live_sequencing_stopped',
        'admin_command_failed','debug_logging_switched_off',
        'retry_refusal_unrecorded','admin_input_refused','consumer_readmission',
        'backup_key_unusable','family_submit_failed'
        ]) AS name
     WHERE position(quote_literal(name) IN events)=0;
    IF missing IS NOT NULL THEN
        RAISE EXCEPTION 'Migration 0248: operational_event_safe does not admit: %', missing;
    END IF;
    SELECT string_agg(name, ', ') INTO missing
      FROM unnest(ARRAY[
        'database_unavailable','storage_integrity','task_failed','system_failure',
        'source_refresh_failed','source_stale','source_tenant_mismatch','source_destructive_change',
        'mail_provider_unavailable','scheduler_lag','worker_unavailable','admin_abuse',
        'family_abuse','limiter_unavailable','limiter_state_lost','publication_ambiguous',
        'production_cleanup_failed','backup_rpo_breach','backup_offsite_failed','backup_key_changed',
        'source_retention_failing','purge_inconsistency','purge_cleanup_failed','automation_approved',
        'automation_irreversible','automation_policy_change','automation_refused','web_unhealthy',
        'family_submit_failed'
        ]) AS name
     WHERE position(quote_literal(name) IN kinds)=0;
    IF missing IS NOT NULL THEN
        RAISE EXCEPTION 'Migration 0248: ops_incident_kind does not admit: %', missing;
    END IF;
    SELECT string_agg(wanted.name, ', ') INTO missing
      FROM (VALUES
        ('stewardship_safe_context_v1','WHEN ''family_submit'' THEN ARRAY[''route'',''failure_kind'',''error_class'',''sqlstate'',''family_duid'',''mode'']'),
        ('stewardship_safe_context_v1','''retry_refusal'',''report_facts'',''submit_health_check'''),
        ('stewardship_operational_log_writer_v1','(''family_submit'',''family_submit_failed'',''CRITICAL'')'),
        ('stewardship_ops_log_receipt_binding_v1','WHEN ''family_submit_failed'' THEN ''family_submit_failed'''),
        ('stewardship_ops_content_v2','WHEN ''family_submit_failed'' THEN ''A Family could not submit their response'''),
        ('stewardship_ops_content_v2','kind=''family_submit_failed'' THEN ''A Family pressed Submit')
      ) AS wanted(name, phrase)
     WHERE (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
             WHERE n.nspname='public' AND p.proname=wanted.name
               AND position(wanted.phrase IN p.prosrc)>0)<>1;
    IF missing IS NOT NULL THEN
        RAISE EXCEPTION 'Migration 0248 did not replace: %', missing;
    END IF;
    IF current_setting('stewardship.migration_0248_acl') IS DISTINCT FROM (
    SELECT string_agg(p.proname||'='||p.proowner::regrole::text||'='
            ||coalesce(p.proacl::text,'default')||'='||p.prosecdef::text||'='||p.provolatile::text
            ||'='||coalesce(p.proconfig::text,''), ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN (
        'stewardship_safe_context_v1','stewardship_operational_log_writer_v1',
        'stewardship_ops_log_receipt_binding_v1','stewardship_ops_content_v2')) THEN
        RAISE EXCEPTION 'Migration 0248 changed a replaced function''s owner, grants or settings';
    END IF;
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_current_submit_failures_v1'
          AND pg_get_function_identity_arguments(p.oid)='window_seconds integer'
          AND p.prosecdef
          AND p.provolatile='s'
          AND p.proconfig OPERATOR(pg_catalog.@>) ARRAY['search_path=pg_catalog, public, pg_temp']
          AND position('session_user NOT IN (''pk_stewardship_web'',''pk_stewardship_worker'')' IN p.prosrc)>0
          AND position('i.resolved_at IS NOT NULL' IN p.prosrc)>0
          AND NOT has_function_privilege('public', p.oid, 'EXECUTE'))<>1 THEN
        RAISE EXCEPTION 'Migration 0248: stewardship_current_submit_failures_v1 is not installed as declared';
    END IF;
END
$check$;
