-- Frozen forward migration file 0279 (the repository-wide file sequence,
-- assigned centrally): the parish's own questions on the Family form, and a
-- Family's answers to them (#1063; the Family page designer's spec, "Own questions").
--
-- This file is installed by its Django migration in the responses app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- Functions:
--   stewardship_family_words_v1             new: whether a value is plain words, for
--     the words of a question and for a written answer
--   stewardship_family_ids_v1               new: whether a list's IDs are in order and
--     none is given a second time, for the questions and for a question's choices
--   stewardship_family_questions_change_v1  new: whether a campaign's questions may
--     follow the earlier ones. Python's twin is campaigns/family_questions.py; one
--     list of cases tests both
--   stewardship_family_page_shown_v1        new: whether every Family has a page; the
--     boxes' rule of 0278, now also the questions'
--   stewardship_family_design_v1            replaced: it asks the two above too
--   stewardship_question_answers_guard_v1   new: the answers are to the campaign's
--     questions, each of its kind, with none missing that is mandatory
--   stewardship_answer_sections_guard_v1    replaced: its text in 0278, with the
--     optional key "questions" and one call, of the function above
--
-- A campaign without the value family_questions, as each one is today, may change as
-- before and takes the answers it took. While a campaign is live, the pointer guard
-- refuses a change of the value, as of every one that it doesn't name as editable.
--
-- None is SECURITY DEFINER, none reads a table, and no refusal holds what a Family
-- wrote. PUBLIC may execute the new ones by default: they only answer or refuse. No
-- table, row, trigger or grant changes, and nothing stored is checked again.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' grants, settings, owners and rights, compared in the DO
-- block. A transaction-local setting holds them: the migration login has no TEMP
-- privilege.
SELECT set_config('stewardship.migration_0279_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text, ';' ORDER BY p.proname)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_family_design_v1',
            'stewardship_answer_sections_guard_v1')), true);

-- Whether a JSON value is a text of at most ``most`` characters with no space of any
-- kind at its ends and at least one character that is seen: not only spaces, joiners,
-- direction marks and the like. With ``lines``, as a Family writes, it may have line
-- ends and tabs. Without, as a parish's words, it has no control character, and no
-- brace, since a placeholder would show as it is.
CREATE FUNCTION public.stewardship_family_words_v1(words jsonb, most integer, lines boolean) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE held text := words#>>'{}';
BEGIN
    IF jsonb_typeof(words) IS DISTINCT FROM 'string' THEN RETURN false; END IF;
    RETURN char_length(held) BETWEEN 1 AND most
        AND held !~ '^[\t\n\r\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]|[\t\n\r\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]$'
        AND held ~ '[^\t\n\r\u0085\u0020\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u2800\u3164\ufe00-\ufe0f\ufeff\uffa0\U000e0000-\U000e0fff]'
        AND held !~ CASE WHEN lines THEN '[\u0001-\u0008\u000b\u000c\u000e-\u001f\u007f]'
            ELSE '[{}\u0001-\u001f\u007f-\u009f]' END;
END $$;

-- Whether the IDs of a list's items may follow those of the earlier list. Each item
-- has a whole number from 1 as its ``id``, no two the same and none above the highest
-- ever given. That one never falls, and an item that wasn't there gets a higher one,
-- so no ID is given twice. Both earlier values are NULL for a new list. Each step
-- returns before a later one could miscast a malformed value.
CREATE FUNCTION public.stewardship_family_ids_v1(before jsonb, before_last jsonb, after jsonb, after_last jsonb) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE kept integer := 0; last integer; ids integer[];
BEGIN
    IF jsonb_typeof(after) IS DISTINCT FROM 'array' OR jsonb_typeof(after_last) IS DISTINCT FROM 'number'
        OR after_last#>>'{}' !~ '^[1-9][0-9]{0,5}$' THEN
        RETURN false;
    END IF;
    IF EXISTS (SELECT 1 FROM jsonb_array_elements(after) e(item)
        WHERE jsonb_typeof(e.item->'id') IS DISTINCT FROM 'number' OR e.item->>'id' !~ '^[1-9][0-9]{0,5}$') THEN
        RETURN false;
    END IF;
    IF before_last#>>'{}' ~ '^[1-9][0-9]{0,5}$' THEN kept := (before_last#>>'{}')::integer; END IF;
    last := (after_last#>>'{}')::integer;
    SELECT coalesce(array_agg((e.item->>'id')::integer),'{}') INTO ids FROM jsonb_array_elements(after) e(item);
    RETURN last>=kept AND cardinality(ids)=(SELECT count(DISTINCT i) FROM unnest(ids) i)
        AND NOT EXISTS (SELECT 1 FROM unnest(ids) i WHERE i>last OR (i<=kept
            AND NOT coalesce(before OPERATOR(pg_catalog.@>) jsonb_build_array(jsonb_build_object('id',i)),false)));
END $$;

-- Whether a campaign's questions may change from ``before`` to ``after``, each NULL
-- for no value. ``after`` is the one stored form: the highest ID ever given, and at
-- most ten questions in the parish's order, each with its page, kind, words and
-- whether it is mandatory, which a tick box can't be. Only a choice has choices: two
-- to ten. A question keeps its kind, since an answer is read by it. Once there was a
-- question, the value stays, also with none left. That a page is in the form is for
-- the function that sees the whole campaign.
CREATE FUNCTION public.stewardship_family_questions_change_v1(before jsonb, after jsonb) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE question jsonb; earlier jsonb; keys text[];
BEGIN
    IF after IS NOT DISTINCT FROM before THEN RETURN true; END IF;
    IF jsonb_typeof(after) IS DISTINCT FROM 'object' THEN RETURN false; END IF;
    IF after - ARRAY['last_id','questions'] <> '{}'::jsonb OR NOT public.stewardship_family_ids_v1(
            before->'questions',before->'last_id',after->'questions',after->'last_id') THEN
        RETURN false;
    END IF;
    IF jsonb_array_length(after->'questions')>10 THEN RETURN false; END IF;
    FOR question IN SELECT e.item FROM jsonb_array_elements(after->'questions') e(item) LOOP
        SELECT array_agg(k ORDER BY k) INTO keys FROM jsonb_object_keys(question) k;
        IF keys<>(CASE WHEN question->'kind'='"choice"'::jsonb
                THEN ARRAY['choices','id','kind','last_choice_id','mandatory','page','words']
                ELSE ARRAY['id','kind','mandatory','page','words'] END)
            OR question->'kind' NOT IN ('"tick"'::jsonb,'"choice"'::jsonb,'"text"'::jsonb)
            OR jsonb_typeof(question->'page')<>'string'
            OR jsonb_typeof(question->'mandatory')<>'boolean'
            OR (question->'kind'='"tick"'::jsonb AND question->'mandatory'='true'::jsonb)
            OR NOT public.stewardship_family_words_v1(question->'words',300,false) THEN
            RETURN false;
        END IF;
        SELECT e.item INTO earlier FROM jsonb_array_elements(before->'questions') e(item)
        WHERE e.item->'id'=question->'id';
        IF earlier->'kind'<>question->'kind' THEN RETURN false; END IF;
        IF question->'kind'='"choice"'::jsonb THEN
            IF NOT public.stewardship_family_ids_v1(earlier->'choices',earlier->'last_choice_id',
                    question->'choices',question->'last_choice_id') THEN
                RETURN false;
            END IF;
            IF jsonb_array_length(question->'choices') NOT BETWEEN 2 AND 10
                OR EXISTS (SELECT 1 FROM jsonb_array_elements(question->'choices') e(choice)
                    WHERE e.choice - ARRAY['id','words'] <> '{}'::jsonb
                        OR NOT public.stewardship_family_words_v1(e.choice->'words',100,false)) THEN
                RETURN false;
            END IF;
        END IF;
    END LOOP;
    RETURN true;
END $$;

-- Whether a page, by its text's slot, is in every Family's form: its module or
-- setting is on, or it is an own page that there is. Not a Member's page, since a
-- household may have none. Whether a Closing page has words, only Python checks.
CREATE FUNCTION public.stewardship_family_page_shown_v1(campaign jsonb, page text) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
BEGIN
    RETURN coalesce(CASE
        WHEN page IN ('welcome','closing') THEN true
        WHEN page IN ('census','financial') THEN campaign->'modules' OPERATOR(pg_catalog.?) page
        WHEN page='additional' THEN campaign->'additional_information'='true'::jsonb
        WHEN page ~ '^own_[1-9][0-9]{0,5}$' THEN campaign->'family_pages'->'own'
            OPERATOR(pg_catalog.@>) jsonb_build_array(jsonb_build_object('id',substr(page,5)::integer))
        ELSE false END,false);
END $$;

-- Whether a campaign's values may follow the earlier ones (NULL for a new campaign),
-- as far as the design of its Family form goes: its pages, its own questions, each on a
-- page that every Family has, and the three "cannot" boxes. The boxes: which are off, in
-- sorted order, and the page of "cannot attend Mass", by its text's slot. With all three
-- on and Welcome the page, there is no value. A box that is itself off holds no page: its
-- own may be off or deleted, also while the campaign is live, when this value can't
-- change. The boxes and the questions' pages are checked only when one of the values
-- they depend on changed.
CREATE OR REPLACE FUNCTION public.stewardship_family_design_v1(before jsonb, after jsonb) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE boxes jsonb := after->'family_boxes'; questions jsonb := after->'family_questions'->'questions'; page text;
BEGIN
    IF NOT public.stewardship_family_pages_change_v1(before->'family_pages',after->'family_pages')
        OR NOT public.stewardship_family_questions_change_v1(before->'family_questions',after->'family_questions') THEN
        RETURN false;
    END IF;
    IF (boxes IS NULL AND questions IS NULL) OR NOT EXISTS (
        SELECT 1 FROM unnest(ARRAY['family_boxes','family_questions','family_pages','modules','additional_information']) k(name)
        WHERE before->k.name IS DISTINCT FROM after->k.name) THEN
        RETURN true;
    END IF;
    IF EXISTS (SELECT 1 FROM jsonb_array_elements(questions) e(question)
        WHERE NOT public.stewardship_family_page_shown_v1(after,e.question->>'page')) THEN
        RETURN false;
    END IF;
    IF boxes IS NULL THEN RETURN true; END IF;
    -- The one stored form, made from what it holds.
    IF jsonb_typeof(boxes->'attend_page') IS DISTINCT FROM 'string' OR boxes IS DISTINCT FROM jsonb_build_object(
        'attend_page',boxes->'attend_page',
        'off',(SELECT coalesce(jsonb_agg(b.name ORDER BY b.position),'[]'::jsonb)
            FROM unnest(ARRAY['cannot_attend','cannot_give','cannot_serve']) WITH ORDINALITY b(name,position)
            WHERE boxes->'off' OPERATOR(pg_catalog.@>) jsonb_build_array(b.name))) THEN
        RETURN false;
    END IF;
    page := boxes->>'attend_page';
    RETURN CASE
        WHEN page='welcome' THEN boxes->'off'<>'[]'::jsonb
        WHEN page !~ '^(own_[1-9][0-9]{0,5}|census|financial|closing|additional)$' THEN false
        WHEN boxes->'off' OPERATOR(pg_catalog.?) 'cannot_attend' THEN true
        ELSE public.stewardship_family_page_shown_v1(after,page) END;
END $$;

-- A Family's answers to the parish's own questions, by the question's ID: ``true`` for
-- a ticked box, a choice's ID, or the text. A question without an answer has no key, so
-- an unticked box hasn't either. The section is there exactly when the campaign asks a
-- question. No refusal holds anything that was answered, and nothing is cast.
CREATE FUNCTION public.stewardship_question_answers_guard_v1(
    response public.stewardship_submission, campaign public.stewardship_campaign_configuration)
    RETURNS void LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    asked jsonb := campaign.values->'family_questions'->'questions';
    given jsonb := response.answers->'questions';
BEGIN
    IF asked IS NULL AND given IS NULL THEN
        RETURN;
    END IF;
    IF coalesce(jsonb_array_length(asked),0)=0 THEN
        IF given IS NOT NULL THEN
            RAISE EXCEPTION 'Submission answers questions that are not asked' USING ERRCODE='23514';
        END IF;
        RETURN;
    END IF;
    IF jsonb_typeof(given) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'Submission must hold its answers to the questions' USING ERRCODE='23514';
    END IF;
    IF EXISTS (
        SELECT 1 FROM jsonb_each(given) answer
        LEFT JOIN jsonb_array_elements(asked) question ON question.value->>'id'=answer.key
        WHERE NOT coalesce(CASE question.value->>'kind'
            WHEN 'tick' THEN answer.value='true'::jsonb
            WHEN 'choice' THEN answer.value::text ~ '^[1-9][0-9]{0,5}$' AND question.value->'choices'
                OPERATOR(pg_catalog.@>) jsonb_build_array(jsonb_build_object('id',answer.value))
            WHEN 'text' THEN public.stewardship_family_words_v1(answer.value,500,true) END,false)) THEN
        RAISE EXCEPTION 'Submission has an answer that its question does not take' USING ERRCODE='23514';
    END IF;
    IF EXISTS (
        SELECT 1 FROM jsonb_array_elements(asked) question
        WHERE question.value->'mandatory'='true'::jsonb
          AND NOT given OPERATOR(pg_catalog.?) (question.value->>'id')) THEN
        RAISE EXCEPTION 'Submission lacks the answer to a mandatory question' USING ERRCODE='23514';
    END IF;
END;
$$;

-- The answers' keys and types, then each section by its own function.
CREATE OR REPLACE FUNCTION public.stewardship_answer_sections_guard_v1(
    response public.stewardship_submission, campaign public.stewardship_campaign_configuration, form_session uuid)
    RETURNS void LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp
AS $$
BEGIN
    IF jsonb_typeof(response.answers) <> 'object'
        OR NOT (response.answers OPERATOR(pg_catalog.?&) ARRAY['schema','family','members','proposed_members','ministries','additional_information','cannot_attend','service'])
        OR response.answers - ARRAY['schema','family','members','proposed_members','ministries','additional_information','financial','cannot_attend','service','questions'] <> '{}'::jsonb
        OR jsonb_typeof(response.answers->'cannot_attend') <> 'boolean'
        OR response.answers->>'schema' IS DISTINCT FROM response.form_schema
        OR jsonb_typeof(response.answers->'family') <> 'object'
        OR jsonb_typeof(response.answers->'members') <> 'object'
        OR jsonb_typeof(response.answers->'proposed_members') <> 'object'
        OR jsonb_typeof(response.answers->'additional_information') <> 'string'
        OR length(response.answers->>'additional_information') > 5000
    THEN
        RAISE EXCEPTION 'Submission aggregate or sequence is invalid' USING ERRCODE='23514';
    END IF;
    IF campaign.values->'modules' OPERATOR(pg_catalog.?) 'financial' THEN
        PERFORM public.stewardship_response_financial_guard_v1(
            response.answers->'financial',campaign.values->'share_options',response.annual_pledge);
    ELSIF response.answers OPERATOR(pg_catalog.?) 'financial' THEN
        RAISE EXCEPTION 'Disabled financial module must omit its answers' USING ERRCODE='23514';
    END IF;
    PERFORM public.stewardship_household_answers_guard_v1(response,campaign,form_session);
    PERFORM public.stewardship_ministry_answers_guard_v1(response,campaign);
    PERFORM public.stewardship_service_answers_guard_v1(response,campaign);
    PERFORM public.stewardship_box_answers_guard_v1(response,campaign);
    PERFORM public.stewardship_question_answers_guard_v1(response,campaign);
    IF (response.answers#>>'{family,mailing_same_as_home}')::boolean
       AND (response.answers#>'{family,home_address}'='null'::jsonb
            OR public.stewardship_response_comparison_v1('home_address',response.answers#>'{family,home_address}')
               IS DISTINCT FROM public.stewardship_response_comparison_v1('mailing_address',response.answers#>'{family,mailing_address}'))
    THEN
        RAISE EXCEPTION 'Submission mailing choice requires matching addresses' USING ERRCODE='23514';
    END IF;
END;
$$;

DO $check$
DECLARE wrong text;
BEGIN
    -- One definition of each, run as its caller, with the arguments, answer,
    -- volatility, search path and body written here (the md5).
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN ('stewardship_family_words_v1','stewardship_family_ids_v1',
              'stewardship_family_questions_change_v1','stewardship_family_page_shown_v1','stewardship_family_design_v1',
              'stewardship_question_answers_guard_v1','stewardship_answer_sections_guard_v1'))<>7
       OR (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND NOT p.prosecdef AND NOT p.proisstrict
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND (p.proname, pg_get_function_identity_arguments(p.oid), p.prorettype::regtype::text, p.provolatile::text, md5(p.prosrc)) IN (
            ('stewardship_family_words_v1','words jsonb, most integer, lines boolean','boolean','i','145f1d6d1661242bf6802212e6a09139'),
            ('stewardship_family_ids_v1','before jsonb, before_last jsonb, after jsonb, after_last jsonb',
             'boolean','i','78e6136f56292d9b8ebf381b6c6b84e2'),
            ('stewardship_family_questions_change_v1','before jsonb, after jsonb','boolean','i','e064023915b6a2ddace66e9a7be554c1'),
            ('stewardship_family_page_shown_v1','campaign jsonb, page text','boolean','i','2923f9eba9c95d490e140c04362c1d17'),
            ('stewardship_family_design_v1','before jsonb, after jsonb','boolean','i','cc1193349679b496cf3bdb6e849b535c'),
            ('stewardship_question_answers_guard_v1',
             'response stewardship_submission, campaign stewardship_campaign_configuration',
             'void','v','0a5064a0bce9a9a62ac52863ce1d646b'),
            ('stewardship_answer_sections_guard_v1',
             'response stewardship_submission, campaign stewardship_campaign_configuration, form_session uuid',
             'void','v','b5d93adbbe070c5f024c11d7a82d70d0')
          ))<>7 THEN
        RAISE EXCEPTION 'Migration 0279: the seven functions of the questions are not installed as written';
    END IF;
    IF current_setting('stewardship.migration_0279_acl', true) IS DISTINCT FROM (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text, ';' ORDER BY p.proname)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_family_design_v1',
            'stewardship_answer_sections_guard_v1')) THEN
        RAISE EXCEPTION 'Migration 0279: a replaced function lost or changed its owner, grants or settings';
    END IF;
    -- Whoever applies a configuration or stores a response runs the new ones: each
    -- has the owner of the table that its trigger guards, and everyone may execute it.
    SELECT string_agg(p.proname,', ' ORDER BY p.proname) INTO wrong
      FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
      JOIN (VALUES ('stewardship_family_words_v1','public.stewardship_submission'::regclass),
                   ('stewardship_family_ids_v1','public.stewardship_system_configuration'::regclass),
                   ('stewardship_family_questions_change_v1','public.stewardship_system_configuration'::regclass),
                   ('stewardship_family_page_shown_v1','public.stewardship_system_configuration'::regclass),
                   ('stewardship_question_answers_guard_v1','public.stewardship_submission'::regclass)
           ) AS guarded(name,relation) ON guarded.name=p.proname
      JOIN pg_class c ON c.oid=guarded.relation
     WHERE n.nspname='public'
       AND (p.proowner<>c.relowner OR NOT has_function_privilege('public',p.oid,'EXECUTE'));
    IF wrong IS NOT NULL THEN
        RAISE EXCEPTION 'Migration 0279: not every login may run %, or its owner is not the table''s', wrong;
    END IF;
    -- Both triggers still check every row: the configuration's on insert and update,
    -- the responses' on delete too.
    IF (SELECT count(*) FROM pg_trigger t
        WHERE t.tgenabled='O' AND t.tgqual IS NULL AND t.tgattr::text=''
          AND (t.tgrelid::regclass::text, t.tgname, t.tgtype::integer, t.tgfoid::regproc::text) IN (
            ('stewardship_system_configuration','stewardship_campaign_pointer_v1',23,'stewardship_campaign_pointer_v1'),
            ('stewardship_submission','stewardship_submission_guard',31,'stewardship_submission_guard_v1')))<>2 THEN
        RAISE EXCEPTION 'Migration 0279: a guard is not the trigger on its table';
    END IF;
END
$check$;
