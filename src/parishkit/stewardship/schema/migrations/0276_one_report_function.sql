-- Frozen forward migration file 0276 (the repository-wide file sequence,
-- assigned centrally): each report reads live and Testing answers through one
-- function, and the live-only ones go (#3903).
--
-- This file is installed by its Django migration in the reports app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- Since #3903's first part the program reads live answers through the functions
-- that take the answers to read. Four functions still called the live-only ones.
-- Each is its last definition whole, with only that call changed:
--   stewardship_financial_export_capture_v1 (0237)
--   stewardship_information_export_capture_v2 (0238)
--   stewardship_ministry_export_capture_v2 (0217)
--   stewardship_leader_email_facts_v1 (0236)
-- Every capture and email stays the same. Both captures with day filters now
-- refuse filters that have no zone at all, which only a release from before 0064
-- sent; the program always sends one, blank when there are no dates. Captures
-- already made are not read again.
--
-- Then fourteen functions that nothing calls any more are dropped, without CASCADE.
--
-- The leader facts function is SECURITY DEFINER, repeated below; the others are
-- not. CREATE OR REPLACE keeps the owner and grants, and the closing DO block
-- compares them with what was recorded first. No table, row or trigger changes,
-- and only functions are locked.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' grants, settings, owner and other attributes before the
-- replacement, compared in the DO block. A transaction-local setting holds them:
-- the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0276_acl', (
    SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_financial_export_capture_v1',
            'stewardship_information_export_capture_v2',
            'stewardship_ministry_export_capture_v2',
            'stewardship_leader_email_facts_v1')), true);

-- From 0237.
CREATE OR REPLACE FUNCTION public.stewardship_financial_export_capture_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    -- An ended export's discard (#1398, migration 0109), run as the schema
    -- owner, may clear the document; nothing else is ever changed.
    IF TG_OP='UPDATE' AND stewardship_export_capture_cleared_v1(
           TG_RELID,to_jsonb(OLD),to_jsonb(NEW)) THEN
        RETURN NEW;
    END IF;
    -- A Testing export's capture goes with its request at go-live
    -- (stewardship_testing_export_purge_v1, 0237); nothing else deletes one.
    IF TG_OP='DELETE' AND stewardship_export_record_purged_v1(TG_TABLE_NAME,to_jsonb(OLD)) THEN
        RETURN OLD;
    END IF;
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Financial export snapshots are immutable' USING ERRCODE='23514';
    END IF;
    PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,false);
    -- Each Family's pledge is for Administrators and Staff with the Family
    -- pledges designation (#3018, migration 0228); a Ministry leader or an
    -- undesignated Staff member never captures it, whatever the
    -- application asked. The role check stays, as earlier migrations'
    -- checks read it.
    IF NOT stewardship_export_authorized_v1(NEW.actor_id)
       OR NOT stewardship_pledges_authorized_v1(NEW.actor_id)
       OR NOT stewardship_export_admitted_v1(NEW.campaign_id,true)
       OR current_user='pk_stewardship_worker'
       OR NOT EXISTS(SELECT 1 FROM stewardship_system_configuration
           WHERE active_configuration_id=NEW.configuration_id)
    THEN RAISE EXCEPTION 'Financial export capture is unavailable' USING ERRCODE='23514'; END IF;
    NEW.created_at:=statement_timestamp();
    IF NEW.parameters OPERATOR(pg_catalog.?) 'mode' THEN
        -- One open Testing rehearsal's pledges (0237, #3151), through 0234's
        -- answers-scoped selection.
        IF NOT stewardship_export_rehearsal_open_v1(NEW.campaign_id,NEW.parameters) THEN
            RAISE EXCEPTION 'Invalid Testing financial export' USING ERRCODE='23514';
        END IF;
        NEW.document:=stewardship_financial_report_v2(NEW.campaign_id,
            NEW.parameters-ARRAY['mode','epoch'],'test',
            stewardship_export_rehearsal_v1(NEW.parameters),NULL,NULL);
    ELSE
        NEW.document:=stewardship_financial_report_v2(NEW.campaign_id,NEW.parameters,
            'live',NULL,NULL,NULL);
    END IF;
    IF NEW.document IS NULL OR NEW.document OPERATOR(pg_catalog.?|) ARRAY['disabled','unavailable'] THEN
        RAISE EXCEPTION 'Financial export inputs are unavailable' USING ERRCODE='23514';
    END IF;
    NEW.source_id:=(NEW.document->'metadata'->>'source_id')::uuid;
    NEW.row_count:=(NEW.document->>'total')::integer;
    RETURN NEW;
END $$;

-- From 0238.
CREATE OR REPLACE FUNCTION public.stewardship_information_export_capture_v2() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    -- An ended export's discard (#1398, migration 0109), run as the schema
    -- owner, may clear the document; nothing else is ever changed.
    IF TG_OP='UPDATE' AND stewardship_export_capture_cleared_v1(
           TG_RELID,to_jsonb(OLD),to_jsonb(NEW)) THEN
        RETURN NEW;
    END IF;
    -- A Testing export's capture goes with its request at go-live
    -- (stewardship_testing_export_purge_v1, 0237); nothing else deletes one.
    IF TG_OP='DELETE' AND stewardship_export_record_purged_v1(TG_TABLE_NAME,to_jsonb(OLD)) THEN
        RETURN OLD;
    END IF;
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Information export snapshots are immutable' USING ERRCODE='23514';
    END IF;
    PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,false);
    IF NOT stewardship_export_authorized_v1(NEW.actor_id)
       OR NOT stewardship_export_admitted_v1(NEW.campaign_id,true)
       OR current_user='pk_stewardship_worker'
       OR NOT EXISTS(SELECT 1 FROM stewardship_system_configuration
           WHERE active_configuration_id=NEW.configuration_id)
    THEN RAISE EXCEPTION 'Information export capture is unavailable' USING ERRCODE='23514'; END IF;
    NEW.created_at:=statement_timestamp();
    -- A Testing rehearsal's requests (0237, #3151) are read in Python
    -- (reports/information_testing.py), so the web supplies that document;
    -- every row must be one of that rehearsal's. Since 0238 a row is a
    -- stored request of the rehearsal, or a text sent before 0238 (named
    -- by its response) of a Family with no stored request in it.
    IF NEW.parameters OPERATOR(pg_catalog.?) 'mode' THEN
        IF NOT stewardship_export_rehearsal_open_v1(NEW.campaign_id,NEW.parameters)
           OR NOT NEW.parameters OPERATOR(pg_catalog.?&) ARRAY['filters','history']
           OR NEW.parameters-ARRAY['filters','history','mode','epoch']<>'{}'::jsonb
           OR jsonb_typeof(NEW.document) IS DISTINCT FROM 'object'
           OR (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(NEW.document) k)
               IS DISTINCT FROM ARRAY['metadata','rows','total']
           OR jsonb_typeof(NEW.document->'rows') IS DISTINCT FROM 'array'
           OR jsonb_typeof(NEW.document->'total') IS DISTINCT FROM 'number'
           OR NOT EXISTS(SELECT 1 FROM stewardship_source_current sc
               WHERE sc.singleton AND sc.snapshot_id::text=NEW.document->'metadata'->>'source_id')
        THEN RAISE EXCEPTION 'Invalid Testing information export' USING ERRCODE='23514'; END IF;
        IF jsonb_array_length(NEW.document->'rows')<>(NEW.document->>'total')::integer
           OR EXISTS(SELECT 1 FROM jsonb_array_elements(NEW.document->'rows') r
               WHERE NOT EXISTS(SELECT 1 FROM stewardship_submission s
                   WHERE s.campaign_id=NEW.campaign_id AND s.mode='test'
                     AND s.rehearsal_epoch_id=stewardship_export_rehearsal_v1(NEW.parameters)
                     AND (EXISTS(SELECT 1 FROM stewardship_additional_information i
                         WHERE i.submission_id=s.id AND i.id::text=r->>'id')
                       OR (s.id::text=r->>'id' AND NOT EXISTS(SELECT 1
                         FROM stewardship_additional_information i
                         JOIN stewardship_submission o ON o.id=i.submission_id
                         WHERE o.family_id=s.family_id AND o.mode='test'
                           AND o.rehearsal_epoch_id=s.rehearsal_epoch_id)))))
        THEN RAISE EXCEPTION 'Invalid Testing information export' USING ERRCODE='23514'; END IF;
        NEW.source_id:=(NEW.document->'metadata'->>'source_id')::uuid;
        NEW.row_count:=(NEW.document->>'total')::integer;
        RETURN NEW;
    END IF;
    -- The live requests. The selection refuses filters without a zone, blank
    -- when there are no dates: days are the browser's (#558).
    NEW.document:=stewardship_information_report_v3(NEW.campaign_id,NEW.parameters,
        'live',NULL);
    IF NEW.document IS NULL THEN
        RAISE EXCEPTION 'Information export inputs are unavailable' USING ERRCODE='23514';
    END IF;
    NEW.source_id:=(NEW.document->'metadata'->>'source_id')::uuid;
    NEW.row_count:=(NEW.document->>'total')::integer;
    RETURN NEW;
END $$;

-- From 0217.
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
       OR NOT filters OPERATOR(pg_catalog.?&) ARRAY['search','activity','history','state','start','end','sort','zone']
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
       -- A zone (#558) is always sent, blank only without dates, and is a
       -- known one.
       OR ((filters->>'start'<>'' OR filters->>'end'<>'') AND filters->>'zone'='')
       OR (filters->>'zone'<>''
           AND NOT EXISTS(SELECT 1 FROM pg_timezone_names WHERE name=stewardship_timezone_name_v1(filters->>'zone')))
    THEN RAISE EXCEPTION 'Invalid Ministry selection' USING ERRCODE='23514'; END IF;
    NEW.created_at:=statement_timestamp();
    -- The live requests.
    NEW.document:=stewardship_ministry_report_v5(NEW.campaign_id,filters,
        (current_scope->>'operational')::boolean,
        ARRAY(SELECT value::bigint FROM jsonb_array_elements_text(current_scope->'ministries')),
        'live',NULL,ministry_id,request_action);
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

-- From 0236.
CREATE OR REPLACE FUNCTION public.stewardship_leader_email_facts_v1(addresses jsonb)
    RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    runtime public.stewardship_system_configuration%ROWTYPE;
    leaders jsonb;
    scope bigint[];
    selection jsonb;
    rehearsal uuid;
BEGIN
    SELECT * INTO runtime FROM public.stewardship_system_configuration;
    WITH led AS MATERIALIZED (
        SELECT DISTINCT leader.email, leader.ministry_duid::bigint AS duid
        FROM public.stewardship_ministry_leaders_v1() leader
    ), users AS MATERIALIZED (
        SELECT rule.email FROM public.stewardship_address_rule rule
        WHERE rule.configuration_id=runtime.active_configuration_id
          AND rule.role='ministry_leader'
          AND (addresses IS NULL OR addresses OPERATOR(pg_catalog.?) rule.email)
    )
    SELECT coalesce(jsonb_agg(jsonb_build_object('email', users.email, 'duids',
            coalesce((SELECT jsonb_agg(led.duid ORDER BY led.duid) FROM led
                      WHERE led.email=users.email), '[]'::jsonb))
        ORDER BY users.email), '[]'::jsonb)
      INTO leaders FROM users;
    SELECT array_agg(DISTINCT duid.value::bigint) INTO scope
    FROM jsonb_array_elements(leaders) item
    CROSS JOIN LATERAL jsonb_array_elements_text(item->'duids') duid(value);
    -- The requests that count now (0236, #3151): in Testing, the campaign's
    -- active rehearsal's; otherwise the live ones.
    IF runtime.mode='testing' THEN
        SELECT e.id INTO rehearsal FROM public.stewardship_rehearsal_epoch e
            WHERE e.campaign_id=runtime.current_campaign_id AND e.state='active';
    END IF;
    IF runtime.current_campaign_id IS NOT NULL AND scope IS NOT NULL THEN
        selection := public.stewardship_ministry_followup_v3(
            runtime.current_campaign_id,
            '{"search": "", "ministry": "", "action": "any", "state": "unresolved", "outcome": "any", "history": "current", "sort": "newest", "assignee": "any", "presence": "current"}'::jsonb,
            false, scope, NULL, CASE WHEN rehearsal IS NULL THEN 'live' ELSE 'test' END,
            rehearsal, NULL, NULL, 0);
    END IF;
    RETURN (
        SELECT coalesce(jsonb_agg(jsonb_build_object('email', item->>'email',
            'ministries', coalesce((
                SELECT jsonb_agg(jsonb_build_object(
                    'duid', (listed.value->>'duid')::integer,
                    'name', listed.value->>'name',
                    'join', (SELECT count(*) FROM jsonb_array_elements(selection->'rows') hit
                             WHERE hit->'ministry_duid'=listed.value->'duid'
                               AND hit->>'action'='join'),
                    'leave', (SELECT count(*) FROM jsonb_array_elements(selection->'rows') hit
                              WHERE hit->'ministry_duid'=listed.value->'duid'
                                AND hit->>'action'='leave'))
                    ORDER BY listed.position)
                FROM jsonb_array_elements(coalesce(selection->'ministries', '[]'::jsonb))
                    WITH ORDINALITY listed(value, position)
                WHERE item->'duids' OPERATOR(pg_catalog.@>) jsonb_build_array(listed.value->'duid')), '[]'::jsonb))
            ORDER BY item->>'email'), '[]'::jsonb)
        FROM jsonb_array_elements(leaders) item);
END $$;
ALTER FUNCTION public.stewardship_leader_email_facts_v1(addresses jsonb) SECURITY DEFINER;
REVOKE ALL ON FUNCTION public.stewardship_leader_email_facts_v1(addresses jsonb) FROM PUBLIC;

-- Callers before what they call.
DROP FUNCTION IF EXISTS public.stewardship_ministry_report_v4(uuid,jsonb,uuid,integer,text,integer,integer);
DROP FUNCTION IF EXISTS public.stewardship_ministry_report_v3(uuid,jsonb,boolean,bigint[],integer,text,integer,integer);
DROP FUNCTION IF EXISTS public.stewardship_ministry_report_v2(uuid,jsonb,uuid,integer,text,integer,integer);
DROP FUNCTION IF EXISTS public.stewardship_ministry_report_v1(uuid,jsonb,boolean,bigint[],integer,text,integer,integer);
DROP FUNCTION IF EXISTS public.stewardship_ministry_followup_v2(uuid,jsonb,uuid,uuid,integer,integer);
DROP FUNCTION IF EXISTS public.stewardship_ministry_followup_v1(uuid,jsonb,boolean,bigint[],uuid,uuid,integer,integer);
DROP FUNCTION IF EXISTS public.stewardship_ministry_packet_v1(uuid,bigint[],boolean,boolean,bigint[]);
DROP FUNCTION IF EXISTS public.stewardship_information_export_capture_v1();
DROP FUNCTION IF EXISTS public.stewardship_information_report_v2(uuid,jsonb,integer,uuid,integer);
DROP FUNCTION IF EXISTS public.stewardship_information_report_v1(uuid,jsonb,integer,uuid,integer);
DROP FUNCTION IF EXISTS public.stewardship_financial_report_v1(uuid,jsonb,integer,integer);
DROP FUNCTION IF EXISTS public.stewardship_limitations_report_v2(uuid,jsonb);
DROP FUNCTION IF EXISTS public.stewardship_limitations_report_v1(uuid,jsonb);
DROP FUNCTION IF EXISTS public.stewardship_directory_report_v1(uuid,jsonb,integer);

DO $check$
DECLARE found text;
BEGIN
    -- Each replaced function has exactly the body above (the md5).
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        JOIN (VALUES
            ('stewardship_financial_export_capture_v1','fdd78e38e23aaa7938657adf9a3e9d7d'),
            ('stewardship_information_export_capture_v2','77ee64cc7159ff1d736cbe7d134dd6e0'),
            ('stewardship_ministry_export_capture_v2','3a00de5d793c3a57b644e3f50bc7eb77'),
            ('stewardship_leader_email_facts_v1','7aabef145fb7a564b06c8f0f963b57e4')
        ) AS wanted(name, body) ON wanted.name=p.proname
        WHERE n.nspname='public' AND md5(p.prosrc)=wanted.body)<>4 THEN
        RAISE EXCEPTION 'Migration 0276: an export capture or the leader facts still read through a live-only function';
    END IF;
    IF current_setting('stewardship.migration_0276_acl', true) IS DISTINCT FROM (
        SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
                ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
                ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text,
                ';' ORDER BY p.oid::regprocedure::text)
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='public' AND p.proname IN (
                'stewardship_financial_export_capture_v1',
                'stewardship_information_export_capture_v2',
                'stewardship_ministry_export_capture_v2',
                'stewardship_leader_email_facts_v1')) THEN
        RAISE EXCEPTION 'Migration 0276: a replaced function lost or changed its owner, grants or settings';
    END IF;
    -- The leader facts run with their owner's rights, and not for everyone.
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_leader_email_facts_v1(jsonb)')
          AND p.prosecdef AND NOT EXISTS (
              SELECT 1 FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
              WHERE a.grantee=0)) THEN
        RAISE EXCEPTION 'Migration 0276: the leader facts are not a definer kept from PUBLIC';
    END IF;
    -- The fourteen are gone, with any arguments, and no function names one.
    SELECT string_agg(p.proname, ', ' ORDER BY p.proname) INTO found
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_directory_report_v1',
            'stewardship_financial_report_v1',
            'stewardship_information_export_capture_v1',
            'stewardship_information_report_v1',
            'stewardship_information_report_v2',
            'stewardship_limitations_report_v1',
            'stewardship_limitations_report_v2',
            'stewardship_ministry_followup_v1',
            'stewardship_ministry_followup_v2',
            'stewardship_ministry_packet_v1',
            'stewardship_ministry_report_v1',
            'stewardship_ministry_report_v2',
            'stewardship_ministry_report_v3',
            'stewardship_ministry_report_v4');
    IF found IS NOT NULL THEN
        RAISE EXCEPTION 'Migration 0276 did not drop %', found;
    END IF;
    SELECT string_agg(p.proname, ', ' ORDER BY p.proname) INTO found
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.prosrc ~ 'stewardship_(directory_report_v1|financial_report_v1|information_export_capture_v1|information_report_v1|information_report_v2|limitations_report_v1|limitations_report_v2|ministry_followup_v1|ministry_followup_v2|ministry_packet_v1|ministry_report_v1|ministry_report_v2|ministry_report_v3|ministry_report_v4)\M';
    IF found IS NOT NULL THEN
        RAISE EXCEPTION 'Migration 0276: % still names a dropped function', found;
    END IF;
    -- What takes their place is there, with the arguments its callers use.
    SELECT string_agg(wanted.name, ', ' ORDER BY wanted.name) INTO found
        FROM unnest(ARRAY[
            'stewardship_financial_report_v2(uuid,jsonb,text,uuid,integer,integer)',
            'stewardship_information_report_v3(uuid,jsonb,text,uuid,integer,uuid,integer)',
            'stewardship_limitations_report_v3(uuid,jsonb,text,uuid)',
            'stewardship_ministry_followup_v3(uuid,jsonb,boolean,bigint[],uuid,text,uuid,uuid,integer,integer)',
            'stewardship_ministry_followup_v4(uuid,jsonb,uuid,text,uuid,uuid,integer,integer)',
            'stewardship_ministry_packet_v2(uuid,bigint[],boolean,boolean,bigint[],text,uuid)',
            'stewardship_ministry_report_v5(uuid,jsonb,boolean,bigint[],text,uuid,integer,text,integer,integer)',
            'stewardship_ministry_report_v6(uuid,jsonb,uuid,text,uuid,integer,text,integer,integer)'
        ]) AS wanted(name) WHERE to_regprocedure('public.'||wanted.name) IS NULL;
    IF found IS NOT NULL THEN
        RAISE EXCEPTION 'Migration 0276: % is missing', found;
    END IF;
    -- In Testing nobody's consent counts, and a leader sees published details only.
    IF (SELECT count(*) FROM pg_proc p
        WHERE (p.oid=to_regprocedure('public.stewardship_ministry_packet_v2(uuid,bigint[],boolean,boolean,bigint[],text,uuid)')
               AND p.prosrc ~ 'r\.cannot_serve IS NOT TRUE\s+AND answers_mode=''live''')
           OR (p.oid=to_regprocedure('public.stewardship_ministry_report_v5(uuid,jsonb,boolean,bigint[],text,uuid,integer,text,integer,integer)')
               AND p.prosrc ~ 'a\.cannot_serve IS NOT TRUE\s+AND answers_mode=''live'''
               AND p.prosrc ~ 'WHEN operational OR answers_mode=''live''\s+OR p\.canonical::jsonb->''publishable''=''true''::jsonb'))<>2 THEN
        RAISE EXCEPTION 'Migration 0276: the Ministry contacts lack their Testing rules';
    END IF;
    IF (SELECT count(*) FROM pg_trigger t
        JOIN (VALUES
            ('financial_export_capture','stewardship_financial_export_snapshot','stewardship_financial_export_capture_v1()'),
            ('information_export_capture','stewardship_information_export_snapshot','stewardship_information_export_capture_v2()'),
            ('ministry_export_capture','stewardship_ministry_export_snapshot','stewardship_ministry_export_capture_v2()')
        ) AS wanted(name, relation, capture) ON wanted.name=t.tgname
          AND t.tgrelid=to_regclass('public.'||wanted.relation)
          AND t.tgfoid=to_regprocedure('public.'||wanted.capture)
        WHERE NOT t.tgisinternal AND t.tgenabled='O' AND t.tgtype=31)<>3 THEN
        RAISE EXCEPTION 'Migration 0276: an export capture trigger is missing, off or calls another function';
    END IF;
END
$check$;
