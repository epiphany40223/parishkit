-- Frozen forward migration file 0268 (the repository-wide file sequence,
-- assigned by the coordinator): a gender is compared as a word (#3717).
--
-- This file is installed by its Django migration in the responses app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- ParishSoft gives a gender as a code (F, M, U), a change holds the word
-- (Female, Male, Unspecified), and an answer left as drawn holds the code. Read
-- as they are, they are two values, so a refresh could not check a gender, one
-- typed before its mark became a Conflict, and a Family that changed nothing
-- made a needless change.
--
-- Objects:
--   stewardship_refresh_value_key_v1         reads a code as its word
--   stewardship_census_entry_taken_back_v1   compares by that key
--
-- The refresh check guard (0249), the census guard and the completeness check
-- (both 0252) compare a field's values by the first function already, so none of
-- them changes here. Its twin is value_key (responses/comparison.py). Only M, F
-- and U count, in either case; any other value is compared as it is, and no
-- other field is read this way. The outer spaces are already off.
-- stewardship_response_comparison_v1, which checks what an answer may be, is
-- left as it is.
--
-- Both are copied from their newest definitions (0249's). In the second, each of
-- its seven comparisons uses the first. A blank ParishSoft value made of spaces
-- alone now counts there as no value, as everywhere else.
--
-- No table, row, trigger, index or grant changes. A change marked entered and
-- never checked is checked by the next refresh, and a change that is a Conflict
-- only for this reason leaves it then. CREATE OR REPLACE keeps the owner and
-- grants, and neither function is SECURITY DEFINER. The file ends with a DO
-- block that refuses to commit unless both are installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The functions' owners, grants, rights and settings, compared in the DO block. A
-- transaction-local setting holds them, not a temporary table: the migration
-- login has no TEMP privilege.
SELECT set_config('stewardship.migration_0268_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
        ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN (
        'stewardship_refresh_value_key_v1','stewardship_census_entry_taken_back_v1')), true);

-- A field's value as every census change is compared: an empty text (a removed
-- value) is no value, and ParishSoft's code for a gender is its word.
CREATE OR REPLACE FUNCTION public.stewardship_refresh_value_key_v1(input_field text, input_value jsonb)
    RETURNS text LANGUAGE sql IMMUTABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT CASE
        WHEN input_field='gender' AND compared.key IN ('M','m') THEN 'Male'
        WHEN input_field='gender' AND compared.key IN ('F','f') THEN 'Female'
        WHEN input_field='gender' AND compared.key IN ('U','u') THEN 'Unspecified'
        ELSE compared.key END
    FROM (SELECT nullif(public.stewardship_response_comparison_v1(input_field,input_value),
        CASE WHEN input_field IN ('prefix','first_name','middle_name','last_name','suffix',
                'nickname','maiden_name','gender','email','home_phone','mobile_phone',
                'work_phone','marital_status','language')
            THEN public.stewardship_response_comparison_v1(input_field,'""'::jsonb) END) AS key) compared
$$;

-- The entered value that a response's answer takes back (0244 says which).
CREATE OR REPLACE FUNCTION public.stewardship_census_entry_taken_back_v1(
    input_submission uuid, input_entity text, input_key text, input_field text)
    RETURNS TABLE(change_id uuid, addition_id uuid, entered_value jsonb)
    LANGUAGE sql STABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
    WITH response AS (
        SELECT s.id, s.family_id, s.campaign_id, s.mode, s.rehearsal_epoch_id, s.family_version, s.shown_items,
            place.path, public.stewardship_refresh_value_key_v1(input_field,nullif(s.answers #> place.path,'""'::jsonb)) AS answer,
            coalesce((SELECT min(own.created_at) FROM public.stewardship_proposed_change own
                WHERE own.submission_id=s.id AND own.entity_kind=input_entity
                  AND own.entity_key=input_key AND own.field=input_field),'infinity') AS made
        FROM public.stewardship_submission s
        CROSS JOIN LATERAL (SELECT CASE input_entity WHEN 'family' THEN ARRAY['family',input_field]
            ELSE ARRAY['members',input_key,input_field] END AS path) place
        WHERE s.id=input_submission AND input_entity IN ('family','member')
          AND input_field NOT IN ('moved_household','deceased_status','death_date')
    ), earlier AS (
        -- The Family's earlier census responses; answer is SQL NULL where one
        -- gave no answer for the field.
        SELECT s.id, s.family_version, s.answers #> r.path AS answer
        FROM response r
        JOIN public.stewardship_submission s ON s.family_id=r.family_id
            AND s.campaign_id=r.campaign_id AND s.mode=r.mode
            AND s.rehearsal_epoch_id IS NOT DISTINCT FROM r.rehearsal_epoch_id
            AND s.family_version<r.family_version
        WHERE s.answers #> ARRAY['family','home_address'] IS NOT NULL
    ), history AS (
        SELECT p.*, earlier.family_version
        FROM earlier JOIN public.stewardship_proposed_change p ON p.submission_id=earlier.id
            AND p.entity_kind=input_entity AND p.entity_key=input_key AND p.field=input_field
    ), entered AS (
        SELECT h.id, h.created_at, h.execution, h.version, h.family_version, step.version AS stepped,
            -- The value carried at that step: the latest Edit before it, for a
            -- step since undone and edited again.
            CASE WHEN given.admin_value_set IS NOT NULL THEN
                    CASE WHEN given.admin_value_set THEN given.admin_value ELSE h.submitted_value END
                WHEN h.admin_value_set THEN h.admin_value ELSE h.submitted_value END AS value
        FROM history h
        LEFT JOIN LATERAL (SELECT max(found.version) AS version FROM (
            SELECT mark.expected_version AS version
            FROM public.stewardship_proposal_resolution mark
            WHERE mark.proposal_id=h.id AND mark.action='entered'
            UNION ALL
            -- An update run's: its preflight found the value in ParishSoft, or
            -- it wrote the value, even for a change an answer replaced or Back
            -- to review reopened since, or the change is queued, or was until
            -- an answer closed it: its write may land all the same. Queueing
            -- and closing each add one to the planned version, but so does
            -- each other step, which left its own trace: a review, a mark or
            -- an undo its row at that version, and a refresh a newer snapshot.
            SELECT planned.proposal_version
            FROM public.stewardship_publication_field planned
            JOIN public.stewardship_publication_entity entity ON entity.id=planned.entity_id
            JOIN public.stewardship_publication_plan plan ON plan.id=entity.plan_id AND NOT plan.testing
            WHERE planned.proposal_id=h.id AND (planned.outcome='already_in_parishsoft'
                OR planned.outcome='write' AND (
                    EXISTS (SELECT 1 FROM public.stewardship_publication_outcome written
                        WHERE written.entity_id=entity.id AND written.result='published')
                    OR planned.proposal_version=h.version-CASE WHEN h.execution='queued' THEN 1
                            WHEN h.execution IN ('superseded','cancelled')
                                AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposal_review other
                                    WHERE other.proposal_id=h.id AND other.expected_version=planned.proposal_version)
                                AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposal_resolution other
                                    WHERE other.proposal_id=h.id AND other.expected_version=planned.proposal_version)
                                AND NOT EXISTS (SELECT 1 FROM public.stewardship_source_snapshot newer
                                    JOIN public.stewardship_source_snapshot known ON known.id=plan.source_snapshot_id
                                    WHERE newer.id=h.current_source_id AND newer.generation>known.generation)
                            THEN 2 END
                        AND EXISTS (SELECT 1 FROM public.stewardship_publication_confirmation confirmed
                            WHERE confirmed.plan_id=plan.id)))
            ) found) step ON true
        LEFT JOIN LATERAL (SELECT review.admin_value_set, review.admin_value
            FROM public.stewardship_proposal_review review
            WHERE review.proposal_id=h.id AND review.expected_version<step.version
            ORDER BY review.expected_version DESC LIMIT 1) given ON true
        WHERE h.execution IN ('published','resolved_upstream') OR step.version IS NOT NULL
        ORDER BY h.family_version DESC LIMIT 1
    ), added AS (
        SELECT addition.id, addition.value
        FROM response r
        JOIN public.stewardship_census_addition addition ON addition.family_id=r.family_id
            AND addition.entity_kind=input_entity AND addition.entity_key=input_key
            AND addition.field=input_field AND addition.created_at<r.made
            AND public.stewardship_addition_rehearsal_v1(addition.family_id,addition.created_at)
                IS NOT DISTINCT FROM r.rehearsal_epoch_id
        JOIN LATERAL (SELECT step.action FROM public.stewardship_census_addition_resolution step
            WHERE step.addition_id=addition.id AND step.created_at<r.made
            ORDER BY step.sequence DESC LIMIT 1) latest ON latest.action='entered'
        WHERE NOT EXISTS (SELECT 1 FROM entered WHERE entered.created_at>addition.created_at)
          -- ParishSoft's value is still the one it had when the parish added
          -- the change: no refresh has read another since.
          AND addition.baseline->'available'='true'::jsonb
          AND public.stewardship_refresh_value_key_v1(input_field,nullif(addition.baseline->'value','""'::jsonb))
              IS NOT DISTINCT FROM r.answer
        ORDER BY addition.created_at DESC LIMIT 1
    )
    SELECT NULL::uuid, added.id, added.value
    FROM response r, added
    WHERE public.stewardship_refresh_value_key_v1(input_field,nullif(added.value,'""'::jsonb)) IS DISTINCT FROM r.answer
    UNION ALL
    SELECT entered.id, NULL::uuid, entered.value
    FROM response r, entered
    CROSS JOIN LATERAL (SELECT public.stewardship_refresh_value_key_v1(
        input_field,nullif(entered.value,'""'::jsonb)) AS value) typed
    -- The Family's latest change of the field since the entered one, if any.
    LEFT JOIN LATERAL (SELECT later.family_version, public.stewardship_refresh_value_key_v1(
            input_field,nullif(later.submitted_value,'""'::jsonb)) AS value
        FROM history later WHERE later.family_version>entered.family_version
        ORDER BY later.family_version DESC LIMIT 1) chosen ON true
    WHERE NOT EXISTS (SELECT 1 FROM added)
      AND typed.value IS DISTINCT FROM r.answer
      AND entered.execution<>'resolved_upstream'
      -- A refresh read the value: its check of this change says so or observed
      -- it, or it stored the value on a later change. One that found another
      -- value in place of a written one (conflict) settles that too.
      AND NOT EXISTS (SELECT 1 FROM public.stewardship_refresh_check k
          WHERE k.proposal_id=entered.id AND k.item_version>coalesce(entered.stepped,entered.version-1)
            AND (k.outcome IN ('confirmed','conflict') OR k.observed->'available'='true'::jsonb
                AND public.stewardship_refresh_value_key_v1(input_field,nullif(k.observed->'value','""'::jsonb))
                    IS NOT DISTINCT FROM typed.value))
      AND NOT EXISTS (SELECT 1 FROM history later
          WHERE later.family_version>entered.family_version AND later.current_available
            AND public.stewardship_refresh_value_key_v1(input_field,nullif(later.current_value,'""'::jsonb))
                IS NOT DISTINCT FROM typed.value)
      -- The Family chose to give up the value. A response that says a Member
      -- moved or died gives no answer for the Member's other fields, and the
      -- next form then shows ParishSoft's values, which the Family did not
      -- choose. So after one, only the Family's latest change counts: it gave
      -- up the value if it was to another one, whatever the form shows now.
      -- Or the form showed the Family the entered change itself, open again
      -- since Staff undid the mark (#3295), and the Family set it back.
      AND (input_entity='family' OR chosen.family_version IS NOT NULL AND chosen.value IS DISTINCT FROM typed.value
          OR NOT EXISTS (SELECT 1 FROM earlier gone WHERE gone.answer IS NULL
              AND gone.family_version>coalesce(chosen.family_version,entered.family_version))
          OR EXISTS (SELECT 1 FROM jsonb_array_elements(r.shown_items) item
              WHERE item->>'item'=entered.id::text AND item->>'shown'<>'baseline'))
$$;

-- Refuse to commit unless the key reads a gender's code as its word and nothing
-- else so, the reading of a value taken back uses it throughout, the three guards
-- still do, and both functions kept their owners, grants, rights and settings.
DO $check$
BEGIN
    IF EXISTS (SELECT 1 FROM (VALUES
            ('gender','"F"','Female'),('gender','"f"','Female'),('gender','" M "','Male'),
            ('gender','"U"','Unspecified'),('gender','"Female"','Female'),('gender','"X"','X'),
            ('gender','""',NULL),('gender','null',NULL),
            ('nickname','"F"','F'),('nickname','""',NULL),('marital_status','"M"','M')
        ) given(field,value,key)
        WHERE public.stewardship_refresh_value_key_v1(given.field,given.value::jsonb)
            IS DISTINCT FROM given.key) THEN
        RAISE EXCEPTION 'Migration 0268: a gender is not read as declared';
    END IF;
    IF (SELECT count(*) FROM pg_proc p
        CROSS JOIN LATERAL regexp_matches(p.prosrc,'stewardship_refresh_value_key_v1\(','g') used
        WHERE p.oid=to_regprocedure('public.stewardship_census_entry_taken_back_v1(uuid,text,text,text)')
          AND strpos(p.prosrc,'stewardship_response_comparison_v1(')=0)<>7 THEN
        RAISE EXCEPTION 'Migration 0268: a value taken back is not compared by the key';
    END IF;
    IF (SELECT count(*) FROM pg_proc p
        WHERE p.oid IN (to_regprocedure('public.stewardship_refresh_check_guard_v1()'),
                to_regprocedure('public.stewardship_response_derived_guard_v1()'),
                to_regprocedure('public.stewardship_submission_effects_v1()'))
          AND strpos(p.prosrc,'stewardship_refresh_value_key_v1(')>0
          AND strpos(p.prosrc,'stewardship_response_comparison_v1(')=0)<>3 THEN
        RAISE EXCEPTION 'Migration 0268: a guard does not compare by the key';
    END IF;
    IF current_setting('stewardship.migration_0268_acl', true) IS DISTINCT FROM (
        SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';' ORDER BY p.proname)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_refresh_value_key_v1','stewardship_census_entry_taken_back_v1')) THEN
        RAISE EXCEPTION 'Migration 0268: a replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
