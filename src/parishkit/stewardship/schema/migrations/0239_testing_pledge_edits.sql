-- Frozen forward migration file 0239 (the repository-wide file sequence,
-- assigned by the coordinator): in Testing mode the Response dashboard's
-- figures and a Testing report email's count a reviewer's Edit of a
-- Testing pledge, as Financial stewardship does since 0238 (#3173, part of
-- #3151; reports spec, "Values in force on Financial stewardship"). This
-- file is installed by its Django migration in the reports app and must
-- never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest.
--
-- Since 0238 staff can Edit a Testing pledge, and Financial stewardship
-- counts that Edit through stewardship_financial_report_v2. The two narrow
-- definers the other pledge figures read the Edits through take no answers
-- scope and read live pledges only: 0184's
-- stewardship_pledge_edits_in_force_v1 (the campaign statistics: the
-- dashboard's Current annual pledges and its export's Summary) and 0185's
-- stewardship_fact_pledge_edits_v1 (the day-by-day figures: a fact
-- generation's Edits, and since #3151 a Testing report email's and the
-- dashboard's Testing chart, which are calculated by the same rule and
-- never stored). So this file adds a scoped twin of each, taking
-- answers_mode ('live' or 'test') and answers_epoch (the rehearsal epoch;
-- NULL for live answers), as 0238's stewardship_pledge_review_states_v2
-- does:
--   * stewardship_pledge_edits_in_force_v2: 0184's body, reading 0238's
--     scoped selection of the Edit in force in place of the live one.
--   * stewardship_fact_pledge_edits_v2: 0185's body, reading the twin above,
--     and the Family's latest Edit row on an answer of the same scope: a
--     Family's pledge decisions are numbered in one sequence whatever
--     answers they were made on (0238), so its latest Edit row overall may
--     be another scope's.
-- Each keeps its original's login check, except that the fact twin also
-- admits the web login: a fact generation is allocated by the worker
-- alone, but the Testing figures are calculated where they are drawn, the
-- dashboard's chart and a report email's Preview on the web login. The web
-- login already reads the Edits in force (0184) and the pledge decisions
-- themselves (Pledges), so it learns nothing new. Each is SECURITY DEFINER
-- with its original's fixed search_path and owner, and no EXECUTE for
-- PUBLIC; database-grants grants it to the web and worker logins
-- (runtime_grants.runtime_functions). The originals stay installed and
-- unchanged: Production, the fact generations and every other caller keep
-- reading them, and the Python callers name a twin only for a Testing
-- scope. No table, row, trigger, grant or credential changes, and no
-- temporary objects. The file ends with a DO block that refuses to commit
-- unless both are installed as declared. Reversing needs its own forward
-- migration.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- stewardship_pledge_edits_in_force_v2: 0184's
-- stewardship_pledge_edits_in_force_v1 with the answers scope.
CREATE FUNCTION public.stewardship_pledge_edits_in_force_v2(
    campaign_uuid uuid, answers_mode text, answers_epoch uuid)
RETURNS TABLE(family_id uuid, submission_id uuid, annual_pledge numeric)
LANGUAGE plpgsql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF session_user NOT IN ('pk_stewardship_web','pk_stewardship_worker') AND NOT pg_has_role(session_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE') THEN
        RAISE EXCEPTION 'Only the web and worker logins read the pledge Edits in force' USING ERRCODE='42501';
    END IF;
    -- 0184's rule on one scope's pledges: the Family's latest decision on
    -- them, when 0238's scoped selection holds it in force and it is
    -- Accepted (edited).
    RETURN QUERY
    SELECT k.family_id,k.submission_id,v.reviewed_annual_pledge::numeric
    FROM public.stewardship_pledge_review_states_v2(campaign_uuid,answers_mode,answers_epoch,NULL) k
    JOIN public.stewardship_pledge_review v ON v.id=k.review_id
    WHERE k.in_force AND v.decision='accepted_edited';
END $$;
ALTER FUNCTION public.stewardship_pledge_edits_in_force_v2(uuid, text, uuid) SECURITY DEFINER;
REVOKE ALL ON FUNCTION public.stewardship_pledge_edits_in_force_v2(uuid, text, uuid) FROM PUBLIC;

-- stewardship_fact_pledge_edits_v2: 0185's stewardship_fact_pledge_edits_v1
-- with the answers scope.
CREATE FUNCTION public.stewardship_fact_pledge_edits_v2(
    campaign_uuid uuid, answers_mode text, answers_epoch uuid)
RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE result jsonb; missing boolean;
BEGIN
    IF session_user NOT IN ('pk_stewardship_web','pk_stewardship_worker') AND NOT pg_has_role(session_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE') THEN
        RAISE EXCEPTION 'Only the web and worker logins read the pledge Edits of a scope'
            USING ERRCODE='42501';
    END IF;
    -- 0185's rule: each Family's Edit in force on the scope's pledges, from
    -- the response its latest Edit row of the same scope reviewed. An Edit
    -- in force with no such row cannot occur; it is refused rather than
    -- left out, so these Edits never silently differ from the twin's.
    SELECT coalesce(jsonb_agg(jsonb_build_object(
            'family_id',e.family_id,
            'from_sequence',d.campaign_sequence,
            'annual_pledge',e.annual_pledge::numeric(14,2)::text,
            'frequency',CASE WHEN e.annual_pledge>0 THEN v.reviewed_frequency END)
            ORDER BY e.family_id),'[]'::jsonb),
        bool_or(d.id IS NULL)
        INTO result, missing
        FROM public.stewardship_pledge_edits_in_force_v2(campaign_uuid,answers_mode,answers_epoch) e
        LEFT JOIN LATERAL (SELECT r.submission_id,r.reviewed_frequency
            FROM public.stewardship_pledge_review r
            JOIN public.stewardship_submission s ON s.id=r.submission_id
                AND s.mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
            WHERE r.family_id=e.family_id AND r.action='edit'
            ORDER BY r.sequence DESC LIMIT 1) v ON true
        LEFT JOIN public.stewardship_submission d ON d.id=v.submission_id;
    IF coalesce(missing,false) THEN
        RAISE EXCEPTION 'A pledge Edit in force has no Edit row' USING ERRCODE='23514';
    END IF;
    RETURN result;
END $$;
ALTER FUNCTION public.stewardship_fact_pledge_edits_v2(uuid, text, uuid) SECURITY DEFINER;
REVOKE ALL ON FUNCTION public.stewardship_fact_pledge_edits_v2(uuid, text, uuid) FROM PUBLIC;

DO $check$
BEGIN
    -- Each twin, once, with its declared arguments: a stable definer in
    -- plpgsql with its original's settings and owner, and the original
    -- still there. CREATE OR REPLACE would drop SECURITY DEFINER, so
    -- prosecdef is checked here.
    IF (SELECT count(*)
        FROM (VALUES
            ('stewardship_pledge_edits_in_force_v2','stewardship_pledge_edits_in_force_v1'),
            ('stewardship_fact_pledge_edits_v2','stewardship_fact_pledge_edits_v1')
        ) w(name,original)
        JOIN pg_proc p ON p.proname=w.name AND p.pronamespace='public'::regnamespace
            AND pg_get_function_identity_arguments(p.oid)
                ='campaign_uuid uuid, answers_mode text, answers_epoch uuid'
        JOIN pg_proc o ON o.proname=w.original AND o.pronamespace='public'::regnamespace
            AND pg_get_function_identity_arguments(o.oid)='campaign_uuid uuid'
        WHERE p.prosecdef AND o.prosecdef AND p.provolatile='s'
          AND p.prolang=(SELECT oid FROM pg_language WHERE lanname='plpgsql')
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND p.proconfig IS NOT DISTINCT FROM o.proconfig
          AND p.proowner=o.proowner)<>2
       OR (SELECT count(*) FROM pg_proc p
           WHERE p.pronamespace='public'::regnamespace
             AND p.proname IN ('stewardship_pledge_edits_in_force_v1',
                 'stewardship_pledge_edits_in_force_v2','stewardship_fact_pledge_edits_v1',
                 'stewardship_fact_pledge_edits_v2'))<>4 THEN
        RAISE EXCEPTION 'Migration 0239 (Testing pledge Edits) is not installed as declared';
    END IF;
    -- The bodies: each login check, and the scope wherever the originals
    -- read live pledges or every decision. An original's body under a twin's
    -- name reads 0181's live selection or 0184's definer, and is refused.
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid='public.stewardship_pledge_edits_in_force_v2(uuid,text,uuid)'::regprocedure
             AND p.prosrc LIKE '%session_user NOT IN (''pk_stewardship_web'',''pk_stewardship_worker'')%'
             AND p.prosrc LIKE '%AND NOT pg_has_role(session_user,%'
             AND p.prosrc LIKE '%FROM public.stewardship_pledge_review_states_v2(campaign_uuid,answers_mode,answers_epoch,NULL) k%'
             AND p.prosrc LIKE '%WHERE k.in_force AND v.decision=''accepted_edited'';%'
             AND p.prosrc NOT LIKE '%stewardship_pledge_review_states_v1%')
       OR NOT EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid='public.stewardship_fact_pledge_edits_v2(uuid,text,uuid)'::regprocedure
             AND p.prosrc LIKE '%session_user NOT IN (''pk_stewardship_web'',''pk_stewardship_worker'')%'
             AND p.prosrc LIKE '%AND NOT pg_has_role(session_user,%'
             AND p.prosrc LIKE '%FROM public.stewardship_pledge_edits_in_force_v2(campaign_uuid,answers_mode,answers_epoch) e%'
             AND p.prosrc LIKE '%AND s.mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch%'
             AND p.prosrc LIKE '%RAISE EXCEPTION ''A pledge Edit in force has no Edit row''%'
             AND p.prosrc NOT LIKE '%stewardship_pledge_edits_in_force_v1%') THEN
        RAISE EXCEPTION 'Migration 0239 (Testing pledge Edits) is not installed as declared';
    END IF;
    -- No EXECUTE for PUBLIC and no grant at all yet: database-grants adds
    -- the web and worker logins' afterwards.
    IF EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid IN ('public.stewardship_pledge_edits_in_force_v2(uuid,text,uuid)'::regprocedure,
                   'public.stewardship_fact_pledge_edits_v2(uuid,text,uuid)'::regprocedure)
             AND (has_function_privilege('public',p.oid,'EXECUTE')
                  OR EXISTS (SELECT 1 FROM aclexplode(p.proacl) a
                      WHERE a.grantee<>p.proowner))) THEN
        RAISE EXCEPTION 'Migration 0239 (Testing pledge Edits) has unexpected grants';
    END IF;
    -- Both plan and run (a column or function they name that is missing
    -- fails here): a campaign that does not exist has no Edit.
    IF EXISTS (SELECT 1 FROM public.stewardship_pledge_edits_in_force_v2(
            '00000000-0000-0000-0000-000000000000','test',
            '00000000-0000-0000-0000-000000000000'))
       OR public.stewardship_fact_pledge_edits_v2('00000000-0000-0000-0000-000000000000',
            'live',NULL)<>'[]'::jsonb THEN
        RAISE EXCEPTION 'Migration 0239 (Testing pledge Edits) cannot read the selections';
    END IF;
END
$check$;
