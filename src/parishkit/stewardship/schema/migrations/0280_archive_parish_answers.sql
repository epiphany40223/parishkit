-- Frozen forward migration file 0280 (the repository-wide file sequence,
-- assigned centrally): the campaign archive's reading of the Families' answers to
-- the parish's own questions (#1063; the campaign history spec, "Archive export").
--
-- This file is installed by its Django migration in the reports app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- Function:
--   stewardship_campaign_archive_questions_v1  new: under a fact set's pins, as
--     stewardship_campaign_archive_answers_v1 (0084), the answers to the parish's
--     questions in each Family's last live response, and which version of the
--     campaign's configuration words them
--
-- It is SECURITY DEFINER, since the general worker has no grant on the answers
-- column, and it hands out nothing else of a response. Only the worker (and the
-- schema owner) may call it: PUBLIC loses EXECUTE here, and the worker's grant
-- follows from runtime_grants.py through the upgrade's database-grants step. No
-- refusal holds an answer. No table, row or trigger changes, and nothing is
-- replaced.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- A Family's last response is the archive's own: the latest submitted, then the
-- highest campaign sequence. One without the section, from a campaign that asks
-- nothing, has no row.
CREATE FUNCTION public.stewardship_campaign_archive_questions_v1(
    fact_set uuid, cutoff timestamp with time zone)
RETURNS TABLE(version bigint, campaign_configuration uuid, answers jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE selected record;
BEGIN
    IF session_user<>'pk_stewardship_worker' AND NOT pg_has_role(session_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE') THEN
        RAISE EXCEPTION 'Only the general worker reads campaign archive answers' USING ERRCODE='42501';
    END IF;
    IF fact_set IS NULL OR cutoff IS NULL THEN
        RAISE EXCEPTION 'Campaign archive answers need a fact set and a cutoff' USING ERRCODE='22023';
    END IF;
    SELECT s.campaign_id, s.submission_watermark INTO selected
    FROM public.stewardship_daily_fact_set s
    WHERE s.id=fact_set AND s.state='ready' AND s.population_scope='historical';
    IF NOT FOUND THEN
        RETURN;
    END IF;
    RETURN QUERY
    SELECT newest.campaign_sequence::bigint, c.id, newest.given
    FROM (
        SELECT DISTINCT ON (r.family_id)
            r.campaign_sequence, r.campaign_id, r.configuration_id, r.answers->'questions' AS given
        FROM public.stewardship_submission r
        WHERE r.campaign_id=selected.campaign_id AND r.mode='live'
          AND r.campaign_sequence<=selected.submission_watermark AND r.submitted_at<cutoff
        ORDER BY r.family_id, r.submitted_at DESC, r.campaign_sequence DESC
    ) newest
    LEFT JOIN public.stewardship_campaign_configuration c
        ON c.configuration_id=newest.configuration_id AND c.record_id=newest.campaign_id
    WHERE newest.given IS NOT NULL
    ORDER BY newest.campaign_sequence;
END $$;
ALTER FUNCTION public.stewardship_campaign_archive_questions_v1(uuid, timestamp with time zone) SECURITY DEFINER;
REVOKE ALL ON FUNCTION public.stewardship_campaign_archive_questions_v1(uuid, timestamp with time zone) FROM PUBLIC;

DO $check$
BEGIN
    -- One definition, with any arguments, and it is the one written here (the md5).
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_campaign_archive_questions_v1')<>1
       OR (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_campaign_archive_questions_v1'
          AND p.prosecdef AND p.provolatile='s' AND p.proretset AND NOT p.proisstrict
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND pg_get_function_identity_arguments(p.oid)='fact_set uuid, cutoff timestamp with time zone'
          AND pg_get_function_result(p.oid)='TABLE(version bigint, campaign_configuration uuid, answers jsonb)'
          AND md5(p.prosrc)='68569035c53df0b99a2b77ab3c81bbbc')<>1 THEN
        RAISE EXCEPTION 'Migration 0280: the archive''s reading of the answers is not installed as written';
    END IF;
    -- It reads with the rights of the owner of the table that holds the answers.
    IF NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        JOIN pg_class c ON c.oid='public.stewardship_submission'::regclass
        WHERE n.nspname='public' AND p.proname='stewardship_campaign_archive_questions_v1'
          AND p.proowner=c.relowner) THEN
        RAISE EXCEPTION 'Migration 0280: the archive''s reading of the answers has another owner than the responses';
    END IF;
    -- Nobody but the owner may execute it yet, PUBLIC (grantee 0) included.
    IF EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        CROSS JOIN LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
        WHERE n.nspname='public' AND p.proname='stewardship_campaign_archive_questions_v1'
          AND a.grantee<>p.proowner) THEN
        RAISE EXCEPTION 'Migration 0280: another login than the owner may already read the archive''s answers';
    END IF;
END
$check$;
