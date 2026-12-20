-- Frozen forward migration file 0258 (the repository-wide file sequence,
-- assigned by the coordinator): a decision on a "cannot participate" answer does
-- not end by a No that nobody gave (#3495; reports spec, "Limitations"). This file
-- is installed by its Django migration in the responses app and must never change
-- once released; tests/stewardship/test_schema_migration_files.py pins its digest.
-- Reversing needs its own forward migration.
--
-- A decision holds until a later response among the same answers (live ones, or
-- one Testing rehearsal's) answers the other way. A Submit from a page that is out
-- of date can store a No for a Member whose Ministries the page did not ask about,
-- and the response then names the Member under "not_asked" in its card_answers
-- (#3490). Nobody gave that No, so stewardship_limitation_in_force_v1 now
-- passes over it, however many there are in a row. A No that the Family gave still
-- ends the decision. The Family's own answer (cannot attend) has no such No: its
-- member_key is empty, which names nobody. A response without card_answers, or
-- without that key, names nobody either, so nothing stored before reads differently.
--
-- The function is its newest earlier definition whole (0238) with one condition and
-- its comment added. Its callers, the decision's guard and the Limitations
-- selection, call it by name and do not change.
--
-- It is not SECURITY DEFINER and no file gives it a REVOKE, GRANT or ALTER, so there
-- is nothing to repeat: CREATE OR REPLACE keeps the owner and grants, and the
-- statement names STABLE and its fixed search_path again. The closing DO block
-- compares all of them with what was recorded first. No table, row or grant changes.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The function's grants, settings, owner and other attributes before the
-- replacement, compared in the DO block. A transaction-local setting holds them:
-- the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0258_acl', (
    SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_limitation_in_force_v1'), true);

-- stewardship_limitation_in_force_v1: copied whole from its newest definition (0238).
CREATE OR REPLACE FUNCTION public.stewardship_limitation_in_force_v1(review uuid)
RETURNS boolean LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    SELECT EXISTS(SELECT 1 FROM stewardship_limitation_review r WHERE r.id=review)
       AND NOT EXISTS(SELECT 1 FROM stewardship_limitation_review r
        JOIN stewardship_submission decided ON decided.id=r.submission_id
        JOIN stewardship_submission later ON later.family_id=decided.family_id
            AND later.campaign_id=decided.campaign_id AND later.mode=decided.mode
            AND later.rehearsal_epoch_id IS NOT DISTINCT FROM decided.rehearsal_epoch_id
            AND later.family_version>decided.family_version
        WHERE r.id=review
          AND stewardship_limitation_stated_v1(later.answers,r.kind,r.member_key)
          AND NOT stewardship_limitation_answer_v1(later.answers,r.kind,r.member_key)
          -- A No stored for a person the submitted page did not ask about, whom
          -- the response names under 'not_asked', is nobody's answer (#3495).
          AND (later.card_answers->'not_asked' OPERATOR(pg_catalog.?) r.member_key) IS NOT TRUE)
$$;

DO $check$
BEGIN
    -- One definition, whose body is exactly the one above (the md5).
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_limitation_in_force_v1'
          AND NOT p.prosecdef AND p.provolatile='s'
          AND p.proconfig[1]='search_path=pg_catalog, public, pg_temp'
          AND md5(p.prosrc)='626dee096c06565e28ebedb86930aabb')<>1 THEN
        RAISE EXCEPTION 'Migration 0258: a limitation decision still ends by a No that nobody gave';
    END IF;
    IF current_setting('stewardship.migration_0258_acl', true) IS DISTINCT FROM (
        SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_limitation_in_force_v1') THEN
        RAISE EXCEPTION 'Migration 0258: the replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
