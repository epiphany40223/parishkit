-- Frozen forward migration file 0302 (the repository-wide file sequence,
-- assigned by the coordinator): a Family that puts its own pledge back over a
-- reviewer's Edit is heard (#4371; review-pipeline spec, "Shown items"). This file
-- is installed by its Django migration in the reports app and must never change once
-- released; tests/stewardship/test_schema_migration_files.py pins its digest.
-- Reversing needs its own forward migration.
--
-- Both functions are copied whole from 0238, each with one change:
--   stewardship_pledge_review_states_v2  a later response that sends the decided
--       answer again ends the decision if its form showed a reviewer's value. Before,
--       only another pledge than the decided one did.
--   stewardship_pledge_stages_v2         ParishSoft's amount to compare with is the
--       one at that response, as for any other changed pledge.
--
-- No row, table, trigger or grant changes, and the previous release goes on working
-- with it. A pledge that a Family put back before this file goes To review by itself,
-- since its stage is read from the responses, unless Staff have marked or decided it
-- since: that decision was made on the newer response and stays. CREATE OR REPLACE
-- keeps the owner and the grants; the closing DO block compares them.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The functions' grants, settings, owner and rights before they are replaced, compared
-- in the DO block. A transaction-local setting holds them: the migration login has no
-- TEMP privilege.
SELECT set_config('stewardship.migration_0302_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
        ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
        ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
        ||'/'||p.proleakproof::text||'/'||p.proparallel::text, ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_pledge_review_states_v2',
        'stewardship_pledge_stages_v2')), true);

-- Each Family's pledge, its latest decision and whether that is in force.
CREATE OR REPLACE FUNCTION public.stewardship_pledge_review_states_v2(
    campaign_uuid uuid, answers_mode text, answers_epoch uuid,
    family_uuid uuid DEFAULT NULL)
RETURNS TABLE(family_id uuid, family_duid bigint, submission_id uuid,
    sequence bigint, stage text, review_id uuid, in_force boolean)
LANGUAGE sql STABLE
-- JIT compilation costs a decision guard's one-Family read about 0.1 s
-- here and saves nothing, as in the reports. search_path stays first so the
-- proconfig order matches an ALTER FUNCTION ... SET jit TO off.
SET search_path TO pg_catalog,public,pg_temp
SET jit TO off AS $$
    WITH current AS (
        SELECT f.id AS family_id,f.family_duid,s.id AS submission_id
        FROM stewardship_family_campaign f
        -- The Family's effective live response, or its latest response in
        -- one Testing rehearsal, as 0234's selections read them, looked up
        -- per Family by its key. As a plain join the planner took the
        -- scoped responses for one row (it cannot estimate IS NOT DISTINCT
        -- FROM) and rescanned the Families once per response: quadratic in
        -- the campaign's Families (#3151). LIMIT 1 (the key is unique) keeps
        -- the lookup from being flattened back into that join.
        JOIN LATERAL (SELECT s.id FROM stewardship_submission s
            WHERE s.id=CASE WHEN answers_mode='live'
                    THEN f.effective_submission_id
                    ELSE (SELECT t.id FROM stewardship_submission t
                        WHERE t.family_id=f.id AND t.campaign_id=f.campaign_id
                          AND t.mode=answers_mode
                          AND t.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
                        ORDER BY t.family_version DESC LIMIT 1) END
                AND s.mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
                AND s.campaign_id=f.campaign_id
                AND s.answers OPERATOR(pg_catalog.?) 'financial'
            LIMIT 1) s ON true
        WHERE f.campaign_id=campaign_uuid AND (family_uuid IS NULL OR f.id=family_uuid)
    )
    SELECT c.family_id,c.family_duid::bigint,c.submission_id,
        -- A Family's decisions are numbered in one row of numbers, whatever
        -- answers they were made on (its unique key): the next one's number
        -- follows them all, and only those of this scope place the pledge.
        coalesce((SELECT max(n.sequence) FROM stewardship_pledge_review n
            WHERE n.family_id=c.family_id),0),
        CASE WHEN NOT coalesce(k.in_force,false) OR l.decision IS NULL THEN 'to_review'
            WHEN l.decision='ignored' THEN 'ignored'
            WHEN l.entered THEN 'entered_by_hand'
            ELSE 'to_enter_by_hand' END,
        l.id,coalesce(k.in_force,false)
    FROM current c
    -- The Family's latest decision on this scope's answers, found per
    -- Family through the decisions' (family, sequence) key. A DISTINCT ON
    -- over every Family's decisions, joined to the scoped current response
    -- (which the planner takes for one row), was rescanned once per Family:
    -- quadratic in the campaign's Families (#3151).
    LEFT JOIN LATERAL (SELECT r.id,r.sequence,r.decision,r.entered,r.answer,
            d.campaign_sequence
        FROM stewardship_pledge_review r
        JOIN stewardship_submission d ON d.id=r.submission_id
            AND d.mode=answers_mode AND d.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
        WHERE r.family_id=c.family_id
        ORDER BY r.sequence DESC LIMIT 1) l ON true
    LEFT JOIN LATERAL (SELECT NOT EXISTS(
            SELECT 1 FROM stewardship_submission x
            WHERE x.family_id=c.family_id AND x.campaign_id=campaign_uuid
              AND x.mode=answers_mode AND x.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
              AND x.campaign_sequence>=l.campaign_sequence
              AND x.answers OPERATOR(pg_catalog.?) 'financial'
              AND (stewardship_pledge_answer_v1(x.answers,x.annual_pledge)
                      IS DISTINCT FROM l.answer
                  -- The decided answer again is a change too when the form
                  -- showed a reviewer's value instead (#4371): the Family
                  -- put its own pledge back. Any reviewer's value counts, not
                  -- only the decision in force's: a form drawn from an Edit
                  -- stays open while Staff mark it or edit again, and the
                  -- Family undid what it saw. An accepted answer is what the
                  -- Family sent, so it stands. Later responses only (>): a
                  -- decision made on this one counts, so an Edit marked on
                  -- it before this file stays too.
                  OR (x.campaign_sequence>l.campaign_sequence AND x.reviewed_view
                      AND l.decision IS DISTINCT FROM 'accepted'
                      AND x.shown_items OPERATOR(pg_catalog.@>)
                          '[{"stream":"financial","shown":"reviewer"}]'::jsonb))
              -- A response drawn as the reviewed form (#1705) that sent back
              -- the edited pledge the form showed (the reviewer's amount and
              -- frequency, the reviewer's share methods when the Edit
              -- changed them (#2177), else the Family's own, and the
              -- Family's own Cannot contribute answer; a zero pledge with
              -- neither) is unchanged.
              AND NOT (x.reviewed_view AND EXISTS (
                  SELECT 1 FROM jsonb_array_elements(x.shown_items) e
                  JOIN stewardship_pledge_review v ON v.id::text=e->>'decision'
                  JOIN stewardship_submission y ON y.id::text=e->>'item'
                  CROSS JOIN LATERAL (SELECT stewardship_pledge_answer_v1(
                      y.answers,y.annual_pledge) AS answer) b
                  WHERE e->>'stream'='financial' AND e->>'shown'='reviewer'
                    AND v.family_id=c.family_id AND y.family_id=c.family_id
                    AND v.reviewed_annual_pledge IS NOT NULL
                    AND stewardship_pledge_answer_v1(x.answers,x.annual_pledge)
                        =jsonb_build_object(
                            'annual_pledge',v.reviewed_annual_pledge::numeric(14,2)::text,
                            'frequency',CASE WHEN v.reviewed_annual_pledge>0
                                THEN coalesce(v.reviewed_frequency,'') ELSE '' END,
                            'cannot_give',CASE WHEN v.reviewed_annual_pledge>0
                                THEN 'false'::jsonb ELSE b.answer->'cannot_give' END,
                            'shares',CASE WHEN v.reviewed_annual_pledge>0
                                THEN coalesce(v.reviewed_shares,b.answer->'shares')
                                ELSE '{}'::jsonb END)))
            ) AS in_force) k ON l.id IS NOT NULL
$$;

-- Each pledge's stage, with its latest refresh check and ParishSoft's amount.
CREATE OR REPLACE FUNCTION public.stewardship_pledge_stages_v2(
    campaign_uuid uuid, answers_mode text, answers_epoch uuid,
    family_uuid uuid DEFAULT NULL)
RETURNS TABLE(family_id uuid, family_duid bigint, submission_id uuid,
    sequence bigint, stage text, base_stage text, review_id uuid,
    in_force boolean, check_outcome text, observed numeric, baseline numeric,
    next_baseline numeric, checks bigint)
LANGUAGE sql STABLE
-- No JIT, as in stewardship_pledge_review_states_v2 above.
SET search_path TO pg_catalog,public,pg_temp
SET jit TO off AS $$
    SELECT i.family_id,i.family_duid,i.submission_id,i.sequence,
        -- Strict phase order (#1890): a confirmed check (ParishSoft holds
        -- C) places only a marked pledge; on a To review or To enter by
        -- hand one, and at the submit (rules 3 and 4), the pledge keeps
        -- its stage and the page says ParishSoft already holds it.
        CASE WHEN k.outcome='confirmed' AND i.stage='entered_by_hand'
                THEN k.outcome
            WHEN k.outcome IN ('conflict','entered_incorrectly')
            THEN k.outcome ELSE i.stage END,
        i.stage,i.review_id,i.in_force,k.outcome,k.observed,
        coalesce(a.known,0)::numeric(24,2),
        CASE WHEN k.outcome='conflict' THEN k.observed ELSE a.known END,
        (SELECT count(*) FROM stewardship_pledge_open_check c
            JOIN stewardship_submission x ON x.id=c.submission_id
                AND x.mode=answers_mode AND x.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
            WHERE c.family_id=i.family_id)
        +(SELECT count(*) FROM stewardship_pledge_refresh_check c
            JOIN stewardship_pledge_review v ON v.id=c.review_id
            JOIN stewardship_submission x ON x.id=v.submission_id
                AND x.mode=answers_mode AND x.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
            WHERE v.family_id=i.family_id)
    FROM stewardship_pledge_review_states_v2(
        campaign_uuid,answers_mode,answers_epoch,family_uuid) i
    JOIN stewardship_submission s ON s.id=i.submission_id
    LEFT JOIN stewardship_pledge_review r ON r.id=i.review_id
    LEFT JOIN LATERAL (
        SELECT x.upcoming_pledge AS answered FROM stewardship_submission x
        WHERE x.family_id=i.family_id AND x.campaign_id=s.campaign_id
          AND x.mode=answers_mode AND x.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
          AND x.answers OPERATOR(pg_catalog.?) 'financial'
          AND x.campaign_sequence<=s.campaign_sequence
          AND NOT EXISTS(SELECT 1 FROM stewardship_submission y
              WHERE y.family_id=i.family_id AND y.campaign_id=s.campaign_id
                AND y.mode=answers_mode AND y.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
                AND y.answers OPERATOR(pg_catalog.?) 'financial'
                AND y.campaign_sequence>=x.campaign_sequence
                AND y.campaign_sequence<=s.campaign_sequence
                AND (stewardship_pledge_answer_v1(y.answers,y.annual_pledge)
                        IS DISTINCT FROM stewardship_pledge_answer_v1(s.answers,s.annual_pledge)
                    -- The answer began again where the Family put it back over
                    -- a reviewer's value (#4371), so ParishSoft's amount of
                    -- that day counts, not the first day's: Staff may have
                    -- typed the reviewer's amount in between, and a refresh
                    -- would take it for ParishSoft's own change, a Conflict.
                    -- An Edit sent back as shown begins nothing; the amount
                    -- alone tells, since a refresh compares nothing else.
                    OR (y.campaign_sequence>x.campaign_sequence AND y.reviewed_view
                        AND EXISTS(SELECT 1 FROM jsonb_array_elements(y.shown_items) e
                            JOIN stewardship_pledge_review v ON v.id::text=e->>'decision'
                                AND v.family_id=y.family_id
                            WHERE e->>'stream'='financial' AND e->>'shown'='reviewer'
                              AND v.reviewed_annual_pledge IS DISTINCT FROM y.annual_pledge))))
        ORDER BY x.campaign_sequence LIMIT 1) run ON true
    CROSS JOIN LATERAL (SELECT CASE WHEN i.in_force AND r.baseline_pledge IS NOT NULL
        THEN r.baseline_pledge ELSE run.answered END AS known) a
    -- Rules 3 and 4: ParishSoft already held the Family's new or changed
    -- pledge at the submit, so nothing is to be entered.
    CROSS JOIN LATERAL (SELECT i.stage='to_review' AND NOT i.in_force
        AND run.answered IS NOT NULL AND run.answered=s.annual_pledge
        AND NOT EXISTS(SELECT 1 FROM stewardship_pledge_review m
            JOIN stewardship_submission x ON x.id=m.submission_id
                AND x.mode=answers_mode AND x.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
            WHERE m.family_id=i.family_id AND m.entered) AS held) z
    LEFT JOIN LATERAL (
        SELECT c.outcome::text AS outcome,c.observed FROM stewardship_pledge_refresh_check c
        WHERE i.stage<>'to_review' AND i.in_force AND c.review_id=i.review_id
        ORDER BY c.created_at DESC,c.id DESC LIMIT 1) d ON true
    -- 0135's open check read: its inner ``s`` is the checked
    -- response and shadows the outer current one inside this subquery.
    LEFT JOIN LATERAL (
        SELECT c.outcome::text AS outcome,c.observed FROM stewardship_pledge_open_check c
        JOIN stewardship_submission s ON s.id=c.submission_id
            AND s.mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
        WHERE i.stage='to_review' AND c.family_id=i.family_id
          AND c.item_version=i.sequence
          AND NOT EXISTS(SELECT 1 FROM stewardship_submission x
              WHERE x.family_id=i.family_id AND x.campaign_id=s.campaign_id
                AND x.mode=answers_mode AND x.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
                AND x.campaign_sequence>=s.campaign_sequence
                AND x.answers OPERATOR(pg_catalog.?) 'financial'
                AND stewardship_pledge_answer_v1(x.answers,x.annual_pledge)
                    IS DISTINCT FROM stewardship_pledge_answer_v1(s.answers,s.annual_pledge))
        ORDER BY c.created_at DESC,c.id DESC LIMIT 1) o ON true
    -- Strict phase order (#1890): an Accept or Edit records a new row, which
    -- no refresh has checked yet, so the To enter by hand pledge carries
    -- the pledge's latest check made while its answer was the same (or,
    -- with none, the submit's hold, rules 3 and 4) when that found
    -- ParishSoft holding the amount to enter: its row keeps saying so until
    -- a refresh checks the new row. It only words the page: the stage, the
    -- refresh (which reads the row's own checks) and the checks' count are
    -- unchanged.
    LEFT JOIN LATERAL (
        SELECT l.observed FROM (
            SELECT c.outcome::text AS outcome,c.observed,c.created_at,c.id
            FROM stewardship_pledge_open_check c
            JOIN stewardship_submission x ON x.id=c.submission_id
                AND x.mode=answers_mode AND x.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
            WHERE c.family_id=i.family_id
              AND stewardship_pledge_answer_v1(x.answers,x.annual_pledge)
                  IS NOT DISTINCT FROM stewardship_pledge_answer_v1(s.answers,s.annual_pledge)
            UNION ALL
            SELECT c.outcome::text,c.observed,c.created_at,c.id
            FROM stewardship_pledge_refresh_check c
            JOIN stewardship_pledge_review v ON v.id=c.review_id
            JOIN stewardship_submission x ON x.id=v.submission_id
                AND x.mode=answers_mode AND x.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
            WHERE v.family_id=i.family_id
              AND v.answer IS NOT DISTINCT FROM stewardship_pledge_answer_v1(s.answers,s.annual_pledge)
            UNION ALL
            SELECT 'confirmed',run.answered,'-infinity'::timestamptz,NULL
            WHERE run.answered IS NOT NULL AND run.answered=s.annual_pledge
              AND NOT EXISTS(SELECT 1 FROM stewardship_pledge_review m
                  JOIN stewardship_submission x ON x.id=m.submission_id
                      AND x.mode=answers_mode AND x.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
                  WHERE m.family_id=i.family_id AND m.entered)
            ORDER BY created_at DESC,id DESC NULLS LAST LIMIT 1) l
        WHERE i.stage='to_enter_by_hand' AND i.in_force AND d.outcome IS NULL
          AND l.outcome='confirmed'
          AND l.observed=CASE WHEN r.decision='accepted_edited' THEN r.reviewed_annual_pledge
              ELSE (r.answer->>'annual_pledge')::numeric END) h ON true
    CROSS JOIN LATERAL (SELECT CASE WHEN z.held OR h.observed IS NOT NULL THEN 'confirmed'
            ELSE coalesce(d.outcome,o.outcome) END AS outcome,
        CASE WHEN z.held THEN run.answered WHEN h.observed IS NOT NULL THEN h.observed
            WHEN d.outcome IS NOT NULL THEN d.observed ELSE o.observed END AS observed) k
$$;

-- Refuse to commit unless both functions are the ones written here (the md5s), once
-- each, run, and kept their owner, grants, rights and settings.
DO $check$
BEGIN
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN ('stewardship_pledge_review_states_v2',
            'stewardship_pledge_stages_v2'))<>2
       OR (SELECT count(*) FROM (VALUES
            ('public.stewardship_pledge_review_states_v2(uuid,text,uuid,uuid)','7020c47483d81449907ce0061a5ebd80'),
            ('public.stewardship_pledge_stages_v2(uuid,text,uuid,uuid)','fa7ed45684d73dfc572c021b8a8c665e'))
            declared(name,body)
        JOIN pg_proc p ON p.oid=to_regprocedure(declared.name)
        WHERE NOT p.prosecdef AND p.provolatile='s'
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp','jit=off']
          AND md5(p.prosrc)=declared.body)<>2 THEN
        RAISE EXCEPTION 'Migration 0302: the pledge selections are not installed as written';
    END IF;
    -- They plan and run (a missing column or function would fail here): a campaign
    -- that does not exist has no pledge.
    IF EXISTS (SELECT 1 FROM public.stewardship_pledge_stages_v2(
            '00000000-0000-0000-0000-000000000000','live',NULL,NULL)) THEN
        RAISE EXCEPTION 'Migration 0302: the pledge selections do not read as declared';
    END IF;
    IF current_setting('stewardship.migration_0302_acl', true) IS DISTINCT FROM (
        SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text, ';' ORDER BY p.proname)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN ('stewardship_pledge_review_states_v2',
            'stewardship_pledge_stages_v2')) THEN
        RAISE EXCEPTION 'Migration 0302: a pledge selection lost or changed its owner, grants or settings';
    END IF;
END
$check$;
