-- Frozen forward migration file 0217 (the repository-wide file sequence,
-- assigned by the coordinator): the Ministry export capture no longer
-- accepts the removed Follow-up packet (#2399; reports spec, "Follow-up
-- packet removed"). This file is installed by its Django migration in the
-- reports app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest. A later
-- change gets its own numbered file.
--
-- The Administrator removed the multi-Ministry Follow-up packet from the
-- Admin portal (#2394, 2026-11-08) without a schema change, so the capture
-- trigger still accepted parameters.action 'packet' with a 'ministries'
-- selection that nothing sends any more. The trigger that captures a
-- Ministry export is ministry_export_capture, which 0064 moved to
-- stewardship_ministry_export_capture_v2 (0109's body is its newest). This
-- file replaces that function in place, copied whole from 0109 with only
-- the packet removed and each ?, ?& and ?| written OPERATOR(pg_catalog.x)
-- (#2166, operations spec, post-launch schema policy):
--   * 'packet' leaves the accepted actions and 'ministries' the accepted
--     keys, so either is refused as invalid parameters, as any unknown
--     action is;
--   * the packet's selection checks, its stewardship_ministry_packet_v1
--     capture and its 'sections' attribution go, with the two variables
--     only they used;
--   * a missing Ministry is required for 'summary' alone.
-- 'summary', 'join' and 'leave' are checked and captured exactly as before.
-- Nothing else changes:
--   * stewardship_ministry_packet_v1 and its EXECUTE grant to the web login
--     stay: the request page and Ministry requests' Export these requests
--     read a leave request's email and phones from it;
--   * stewardship_ministry_export_capture_v1 (the baseline's, last replaced
--     by 0045) has had no trigger since 0064 and is left as it is;
--   * existing captures and export requests stay; a packet's capture was
--     already cleared when its export ended (#1398).
-- The function is not SECURITY DEFINER, before or after, and has no ALTER
-- in its earlier files, so there is nothing to repeat; CREATE OR REPLACE
-- keeps its owner, grants and settings. No table, row, grant or credential
-- changes. The file ends with a DO block that refuses to commit unless the
-- new body is installed as declared, so it refuses 0109's body. Reversing
-- needs its own forward migration.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced function's grants, owner and settings before the
-- replacement (with how many definitions there are), compared in the DO
-- block. A transaction-local setting holds them: the migration login has no
-- TEMP privilege.
SELECT set_config('stewardship.migration_0217_acl', (
    SELECT count(*)||':'||coalesce(string_agg(coalesce(p.proacl::text,'default')
            ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
            ||'/'||p.proowner::regrole::text,';'),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_ministry_export_capture_v2'), true);

-- stewardship_ministry_export_capture_v2: copied from its newest definition (0109).
CREATE OR REPLACE FUNCTION public.stewardship_ministry_export_capture_v2() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE current_scope jsonb; filters jsonb; ministry_id integer; request_action text;
BEGIN
    -- An ended export's discard (#1398, migration 0109), run as the schema
    -- owner, may clear the document; nothing else is ever changed.
    IF TG_OP='UPDATE' AND stewardship_export_capture_cleared_v1(
           TG_RELID,to_jsonb(OLD),to_jsonb(NEW)) THEN
        RETURN NEW;
    END IF;
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Ministry export snapshots are immutable' USING ERRCODE='23514';
    END IF;
    PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,false);
    current_scope:=stewardship_ministry_scope_v1(NEW.actor_id);
    IF current_scope IS NULL
       OR NOT stewardship_export_admitted_v1(NEW.campaign_id,true)
       OR current_user='pk_stewardship_worker'
       OR NOT EXISTS(SELECT 1 FROM stewardship_system_configuration
           WHERE active_configuration_id=NEW.configuration_id)
    THEN RAISE EXCEPTION 'Ministry export capture is unavailable' USING ERRCODE='23514'; END IF;
    -- Closed parameters have identical meanings in HTML and immutable capture.
    filters:=NEW.parameters->'filters';
    request_action:=NEW.parameters->>'action';
    -- The multi-Ministry Follow-up was removed (#2399): neither its action
    -- nor its selection of Ministries is accepted.
    IF jsonb_typeof(NEW.parameters) IS DISTINCT FROM 'object'
       OR NOT NEW.parameters OPERATOR(pg_catalog.?&) ARRAY['filters','ministry','action']
       OR NEW.parameters-ARRAY['filters','ministry','action']<>'{}'::jsonb
       OR jsonb_typeof(filters) IS DISTINCT FROM 'object'
       OR NOT filters OPERATOR(pg_catalog.?&) ARRAY['search','activity','history','state','start','end','sort']
       OR filters-ARRAY['search','activity','history','state','start','end','sort','zone']<>'{}'::jsonb
       OR EXISTS(SELECT 1 FROM jsonb_each(filters) f WHERE jsonb_typeof(f.value)<>'string')
       OR octet_length(filters->>'search')>131072
       OR filters->>'activity' NOT IN ('any','active','inactive','unavailable')
       OR filters->>'history' NOT IN ('current','all')
       OR filters->>'state' NOT IN ('any','unresolved','new','assigned','in_progress',
           'resolved','closed_no_response','cancelled','superseded')
       OR filters->>'sort' NOT IN ('name','name_desc','newest','oldest','duid','duid_desc')
       OR request_action IS NULL
       OR request_action NOT IN ('summary','join','leave')
    THEN RAISE EXCEPTION 'Invalid Ministry export parameters' USING ERRCODE='23514'; END IF;
    IF NEW.parameters->'ministry'<>'null'::jsonb THEN
        IF jsonb_typeof(NEW.parameters->'ministry')<>'number'
           OR NOT (NEW.parameters->>'ministry') ~ '^[1-9][0-9]{0,9}$'
           OR (NEW.parameters->>'ministry')::bigint>2147483647
        THEN RAISE EXCEPTION 'Invalid Ministry selection' USING ERRCODE='23514'; END IF;
        ministry_id:=(NEW.parameters->>'ministry')::integer;
    END IF;
    IF (ministry_id IS NULL) IS DISTINCT FROM (request_action='summary')
       OR (request_action='summary' AND (filters->>'history'<>'current'
           OR filters->>'state'<>'any' OR filters->>'start'<>'' OR filters->>'end'<>''
           OR filters->>'sort' NOT IN ('name','name_desc','duid','duid_desc')))
       OR EXISTS(SELECT 1 FROM jsonb_each_text(filters) f
           WHERE f.key IN ('start','end') AND f.value<>'' AND (
               NOT f.value ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
               OR NOT pg_input_is_valid(f.value,'date')))
       OR (filters->>'start'<>'' AND filters->>'end'<>''
           AND filters->>'start'>filters->>'end')
       -- A zone (#558) is required with a date and always a known one.
       OR (filters OPERATOR(pg_catalog.?) 'zone' AND (filters->>'start'<>'' OR filters->>'end'<>'')
           AND filters->>'zone'='')
       OR (filters OPERATOR(pg_catalog.?) 'zone' AND filters->>'zone'<>''
           AND NOT EXISTS(SELECT 1 FROM pg_timezone_names WHERE name=stewardship_timezone_name_v1(filters->>'zone')))
    THEN RAISE EXCEPTION 'Invalid Ministry selection' USING ERRCODE='23514'; END IF;
    NEW.created_at:=statement_timestamp();
    -- Filters with a zone are browser-local days (#558); without one they
    -- are the campaign-zone days of a release from before 0064.
    NEW.document:=CASE WHEN filters OPERATOR(pg_catalog.?) 'zone'
        THEN stewardship_ministry_report_v3(NEW.campaign_id,filters,
        (current_scope->>'operational')::boolean,
        ARRAY(SELECT value::bigint FROM jsonb_array_elements_text(current_scope->'ministries')),
        ministry_id,request_action)
        ELSE stewardship_ministry_report_v1(NEW.campaign_id,filters,
        (current_scope->>'operational')::boolean,
        ARRAY(SELECT value::bigint FROM jsonb_array_elements_text(current_scope->'ministries')),
        ministry_id,request_action) END;
    IF NEW.document IS NULL OR NEW.document OPERATOR(pg_catalog.?|) ARRAY['disabled','unavailable']
       OR (NEW.document->'authorized'<>'true'::jsonb AND
           (ministry_id IS NOT NULL OR current_scope->'operational'<>'true'::jsonb))
    THEN RAISE EXCEPTION 'Ministry export inputs are unavailable' USING ERRCODE='23514'; END IF;
    -- Lifecycle authority intentionally covers the whole selected policy scope.
    -- Audit attribution instead names only Ministries present after filtering,
    -- including a named empty detail section but not an empty summary result.
    NEW.authorization_scope:=NEW.document->'authorization_scope' || jsonb_build_object(
        'result_ministries',coalesce((SELECT jsonb_agg((value->>'duid')::bigint
            ORDER BY (value->>'duid')::bigint)
            FROM jsonb_array_elements(NEW.document->'summaries')), '[]'::jsonb));
    NEW.source_id:=(NEW.document->'metadata'->>'source_id')::uuid;
    NEW.row_count:=(NEW.document->>'total')::integer;
    RETURN NEW;
END $$;

-- Refuse to commit unless the new body is installed as declared: one
-- definition, an invoker trigger function with its pinned path, no packet
-- left (so 0109's body is refused), the other actions' captures and the
-- discard's admission kept, every operator qualified; the capture trigger
-- still calls it for every row event; the packet projection the leave
-- contacts read is still there; and the grants, owner and settings are
-- unchanged.
DO $check$
BEGIN
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_ministry_export_capture_v2'
          AND pg_get_function_identity_arguments(p.oid)=''
          AND NOT p.prosecdef AND p.provolatile='v'
          AND p.prorettype='trigger'::regtype
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND p.prosrc NOT LIKE '%''packet''%'
          AND p.prosrc NOT LIKE '%stewardship_ministry_packet_v1%'
          AND p.prosrc NOT LIKE '%NEW.parameters->''ministries''%'
          AND p.prosrc NOT LIKE '%''sections''%'
          AND p.prosrc LIKE '%NEW.parameters-ARRAY[''filters'',''ministry'',''action'']<>''{}''::jsonb%'
          AND p.prosrc LIKE '%request_action NOT IN (''summary'',''join'',''leave'')%'
          AND p.prosrc LIKE '%(ministry_id IS NULL) IS DISTINCT FROM (request_action=''summary'')%'
          AND p.prosrc LIKE '%(#2399)%'
          AND p.prosrc LIKE '%stewardship_export_capture_cleared_v1(%'
          AND p.prosrc LIKE '%THEN stewardship_ministry_report_v3(NEW.campaign_id,filters,%'
          AND p.prosrc LIKE '%ELSE stewardship_ministry_report_v1(NEW.campaign_id,filters,%'
          AND p.prosrc LIKE '%FROM jsonb_array_elements(NEW.document->''summaries'')%'
          AND p.prosrc !~ '\s(\?[|&]?|@>|<@)\s')<>1
       OR (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
           WHERE n.nspname='public' AND p.proname='stewardship_ministry_export_capture_v2')<>1
    THEN
        RAISE EXCEPTION 'Migration 0217 (no Follow-up packet capture) did not replace stewardship_ministry_export_capture_v2';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_trigger t
        WHERE NOT t.tgisinternal AND t.tgenabled='O' AND t.tgtype=31
          AND t.tgname='ministry_export_capture'
          AND t.tgrelid='public.stewardship_ministry_export_snapshot'::regclass
          AND t.tgfoid='public.stewardship_ministry_export_capture_v2()'::regprocedure)
    THEN
        RAISE EXCEPTION 'Migration 0217: the Ministry export capture trigger does not call stewardship_ministry_export_capture_v2';
    END IF;
    IF to_regprocedure('public.stewardship_ministry_packet_v1(uuid,bigint[],boolean,boolean,bigint[])') IS NULL
    THEN
        RAISE EXCEPTION 'Migration 0217: stewardship_ministry_packet_v1 is missing';
    END IF;
    -- CREATE OR REPLACE keeps the grants, owner and settings; check that
    -- nothing changed them.
    IF (SELECT count(*)||':'||coalesce(string_agg(coalesce(p.proacl::text,'default')
                ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
                ||'/'||p.proowner::regrole::text,';'),'')
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_ministry_export_capture_v2')
        IS DISTINCT FROM current_setting('stewardship.migration_0217_acl', true) THEN
        RAISE EXCEPTION 'Migration 0217 changed stewardship_ministry_export_capture_v2''s grants, owner or settings';
    END IF;
END
$check$;
