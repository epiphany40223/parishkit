-- Frozen forward migration file 0238 (the repository-wide file sequence,
-- assigned by the coordinator): Pledges, Limitations and Additional
-- information can be reviewed in Testing (#3151 slice 3, part 2; review
-- pipeline spec, "Testing answers on a worklist"). This file is installed by
-- its Django migration in the responses app and must never change once
-- released; tests/stewardship/test_schema_migration_files.py pins its digest
-- and checks that its copies of the guards the fresh-install baseline holds
-- (schema/guards.sql, schema/information_followup.sql) equal them.
--
-- 0235 let census changes and Ministry requests be reviewed in Testing and
-- holds the one rule of what may be reviewed now, stewardship_answers_open_v1.
-- The guards of the other three streams ask the same rule here. What a
-- decision compares its item with (the Family's current response, its other
-- decisions, a later response) is of the item's own answers: live ones, or
-- one Testing rehearsal's. So a Testing decision never touches a live item,
-- nor a live one a Testing item.
--
--   * Pledges. stewardship_pledge_review_states_v2 and
--     stewardship_pledge_stages_v2 place the pledges of one answers scope;
--     the v1 functions read live pledges through them. The decision and
--     check guards and the refresh's selection use them, and Financial
--     stewardship's selection counts an Edit of a Testing pledge. The
--     report figures' watermark counts decisions on live pledges only,
--     since going live deletes the others.
--   * Limitations. Whether a decision holds, its guard and the list's
--     selection read one scope.
--   * Additional information. A Testing response makes a request as a live
--     one does, and replaces or withdraws its rehearsal's own. One submitted
--     before this file made none; the Family's next response then makes it.
--     stewardship_information_report_v3 is the list's scoped selection.
--     What lists a rehearsal's requests elsewhere reads them as Production
--     does, from the stored requests, with the earlier text beside them:
--     the report emails' stewardship_report_email_requests_v3 (0236) and
--     the information export's capture (0237, which checks the rows the web
--     supplies). So a decision on a Testing request shows in a report email
--     and an export as a live one's does.
--
-- A Family's pledge decisions, and an answer's limitation decisions, keep
-- one row of numbers whatever answers they were made on, as their unique
-- keys require. For a live answer every check reads what it read before.
-- The scoped selections look each Family's response up by itself (a
-- LATERAL lookup by its key), so a read grows with the campaign's Families,
-- not with their square, live answers included (#3151).
--
-- The new functions run with their caller's rights. Of the replaced ones,
-- three are SECURITY DEFINER (stewardship_pledge_refresh_items_v2,
-- stewardship_pledge_review_watermark_v1 and
-- stewardship_report_email_requests_v3): each is followed by its ALTER,
-- since CREATE OR REPLACE drops it, and owners, grants and settings are
-- compared below. No lock is added or moved. No table, row, trigger, grant
-- or credential changes, and no temporary objects. The file ends with a DO
-- block that refuses to commit unless all of it is installed as declared.
-- Reversing needs its own forward migration.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' owner, grants, settings and rights before the
-- replacement, compared in the DO block. A transaction-local setting holds
-- them, not a temporary table: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0238_acl', (
    SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
        ORDER BY p.proname),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN (
        'stewardship_pledge_review_states_v1',
        'stewardship_pledge_stages_v1',
        'stewardship_pledge_review_guard_v1',
        'stewardship_pledge_refresh_items_v2',
        'stewardship_pledge_open_check_guard_v1',
        'stewardship_pledge_review_watermark_v1',
        'stewardship_financial_report_v2',
        'stewardship_limitation_in_force_v1',
        'stewardship_limitation_review_guard_v1',
        'stewardship_limitations_report_v3',
        'stewardship_limitations_report_v2',
        'stewardship_response_derived_guard_v1',
        'stewardship_response_successor_v1',
        'stewardship_submission_effects_v1',
        'stewardship_information_revision_guard_v1',
        'stewardship_information_report_v2',
        'stewardship_report_email_requests_v3',
        'stewardship_information_export_capture_v2')), true);

-- stewardship_pledge_review_states_v2: stewardship_pledge_review_states_v1
-- (0181) with the answers scope.
CREATE FUNCTION public.stewardship_pledge_review_states_v2(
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
              AND stewardship_pledge_answer_v1(x.answers,x.annual_pledge)
                  IS DISTINCT FROM l.answer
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

-- The live pledges, as before; one body places both.
CREATE OR REPLACE FUNCTION public.stewardship_pledge_review_states_v1(
    campaign_uuid uuid, family_uuid uuid DEFAULT NULL)
RETURNS TABLE(family_id uuid, family_duid bigint, submission_id uuid,
    sequence bigint, stage text, review_id uuid, in_force boolean)
LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    SELECT * FROM public.stewardship_pledge_review_states_v2(
        campaign_uuid,'live',NULL,family_uuid)
$$;

-- stewardship_pledge_stages_v2: stewardship_pledge_stages_v1 (0159) with the
-- answers scope: every response, decision and refresh check it reads is of it.
CREATE FUNCTION public.stewardship_pledge_stages_v2(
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
                AND stewardship_pledge_answer_v1(y.answers,y.annual_pledge)
                    IS DISTINCT FROM stewardship_pledge_answer_v1(s.answers,s.annual_pledge))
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

-- The live pledges, as before; one body places both.
CREATE OR REPLACE FUNCTION public.stewardship_pledge_stages_v1(
    campaign_uuid uuid, family_uuid uuid DEFAULT NULL)
RETURNS TABLE(family_id uuid, family_duid bigint, submission_id uuid,
    sequence bigint, stage text, base_stage text, review_id uuid,
    in_force boolean, check_outcome text, observed numeric, baseline numeric,
    next_baseline numeric, checks bigint)
LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    SELECT * FROM public.stewardship_pledge_stages_v2(
        campaign_uuid,'live',NULL,family_uuid)
$$;

-- A decision on a pledge. Newest definition: 0228_family_pledges.sql.
CREATE OR REPLACE FUNCTION public.stewardship_pledge_review_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE family public.stewardship_family_campaign%ROWTYPE;
    response public.stewardship_submission%ROWTYPE;
    prior public.stewardship_pledge_review%ROWTYPE;
    item record; offered boolean; shares_ok boolean;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Pledge reviews are immutable' USING ERRCODE='23514';
    END IF;
    -- The writers' order, which the Family submit holds too: the item read
    -- below cannot change before this transaction commits.
    IF NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
        AND locktype='advisory' AND classid=736220 AND objid=1 AND objsubid=2
        AND mode='ExclusiveLock' AND granted) THEN
        RAISE EXCEPTION 'Pledge review requires ordered admission' USING ERRCODE='23514';
    END IF;
    SELECT * INTO family FROM public.stewardship_family_campaign WHERE id=NEW.family_id;
    SELECT * INTO response FROM public.stewardship_submission WHERE id=NEW.submission_id;
    -- The Family's pledge among the answers this response belongs to: live
    -- ones, or its own Testing rehearsal's.
    SELECT * INTO item FROM public.stewardship_pledge_stages_v2(
        family.campaign_id,response.mode,response.rehearsal_epoch_id,NEW.family_id);
    SELECT * INTO prior FROM public.stewardship_pledge_review WHERE id=item.review_id;
    -- Whether the item's stage offers the row's action. (Computed here: a
    -- CASE inside the IF below would end its condition at the first THEN.)
    offered:=CASE NEW.action
        WHEN 'accept' THEN item.stage IN ('to_review','conflict')
        WHEN 'edit' THEN item.stage IN ('to_review','conflict')
        WHEN 'ignore' THEN item.stage IN ('to_review','conflict')
        WHEN 'back_to_review' THEN CASE
            -- Undoing a decision clears it; reopening an ignored pledge
            -- takes an optional note, as any decision does (#1889).
            WHEN item.stage='to_enter_by_hand' THEN NEW.decision IS NULL
            WHEN item.stage='ignored' THEN NEW.decision IS NULL
            -- Undoing a terminal step (#1840) needs a reason and removes
            -- only the step: the decision its rows keep in force, with its
            -- values and share methods (#2177), stays (To enter by hand);
            -- with none behind it (a pledge ParishSoft already held) it
            -- keeps none (To review).
            WHEN item.stage IN ('entered_by_hand','entered_incorrectly','confirmed')
                THEN NEW.note ~ '\S' AND CASE
                    WHEN item.base_stage IN ('to_enter_by_hand','entered_by_hand')
                        THEN NEW.decision IS NOT NULL
                            AND ROW(NEW.decision,NEW.reviewed_annual_pledge,
                                NEW.reviewed_frequency,NEW.reviewed_shares)
                            IS NOT DISTINCT FROM
                            ROW(prior.decision,prior.reviewed_annual_pledge,
                                prior.reviewed_frequency,prior.reviewed_shares)
                    WHEN item.base_stage='to_review' THEN NEW.decision IS NULL
                    ELSE false END
            ELSE false END
        -- The mark carries the decision in force, its values and its share
        -- methods (#2177).
        WHEN 'entered_by_hand' THEN item.stage='to_enter_by_hand'
            AND ROW(NEW.decision,NEW.reviewed_annual_pledge,NEW.reviewed_frequency,
                NEW.reviewed_shares)
                IS NOT DISTINCT FROM
                ROW(prior.decision,prior.reviewed_annual_pledge,prior.reviewed_frequency,
                    prior.reviewed_shares)
        ELSE false END;
    -- An Edit's share methods (#2177), as the Family form stores them: an
    -- object of option ids, each with its Other text within the form's
    -- 2,000-character limit ("" for a method without text), and never the
    -- Family's own share methods, which NULL already carries. Rows that
    -- carry a decision forward are compared with it above. (Computed here,
    -- as above; jsonb_each reads only an object.)
    shares_ok:=CASE
        WHEN NEW.reviewed_shares IS NULL THEN true
        WHEN NEW.action<>'edit' THEN true
        WHEN jsonb_typeof(NEW.reviewed_shares)<>'object' THEN false
        ELSE NOT EXISTS (SELECT 1 FROM jsonb_each(NEW.reviewed_shares) e
                WHERE jsonb_typeof(e.value)<>'string'
                   OR length(e.value #>> '{}')>2000)
            AND NEW.reviewed_shares IS DISTINCT FROM
                public.stewardship_pledge_answer_v1(response.answers,
                    response.annual_pledge)->'shares' END;
    IF family.id IS NULL OR response.id IS NULL OR item.family_id IS NULL
       -- Answers that may be reviewed now (0235).
       OR NOT public.stewardship_answers_open_v1(response.rehearsal_epoch_id,
           response.campaign_id)
       -- The Family's current response, and the item's next version.
       OR item.submission_id IS DISTINCT FROM NEW.submission_id
       OR NEW.sequence IS DISTINCT FROM item.sequence+1
       -- An Administrator, or a Staff member with the Family pledges
       -- designation (#3018, migration 0228); a Ministry leader never
       -- decides on a pledge. The role check stays, as earlier
       -- migrations' checks read it.
       OR NOT public.stewardship_export_authorized_v1(NEW.actor_id,false)
       OR NOT public.stewardship_pledges_authorized_v1(NEW.actor_id)
       OR NOT public.stewardship_export_admitted_v1(family.campaign_id,true)
       OR length(NEW.note)>2000
       -- A mark records ParishSoft's upcoming-year amount from the current
       -- snapshot, or none (#1704); pledge_review_mark_shape keeps it to
       -- marks. A known amount is never NULL, even where the snapshot has
       -- none to compare with.
       OR (NEW.marked_pledge_known AND (NEW.marked_pledge IS NULL
           OR NEW.marked_pledge IS DISTINCT FROM
           public.stewardship_pledge_upcoming_v1(
               (SELECT c.snapshot_id FROM public.stewardship_source_current c
                WHERE c.singleton),family.campaign_id,family.family_duid)))
       OR NOT coalesce(offered,false)
       OR NOT coalesce(shares_ok,false)
    THEN RAISE EXCEPTION 'Pledge review lacks current authority, version or state'
        USING ERRCODE='23514'; END IF;
    -- The answer decided on, the item's A after the row and the attribution
    -- time are database-owned.
    NEW.answer:=public.stewardship_pledge_answer_v1(response.answers,response.annual_pledge);
    NEW.baseline_pledge:=item.next_baseline;
    NEW.created_at:=statement_timestamp();
    RETURN NEW;
END $$;

-- The pledges a ParishSoft refresh checks. Newest definition:
-- 0135_pledge_conflicts.sql.
CREATE OR REPLACE FUNCTION public.stewardship_pledge_refresh_items_v2(
    campaign_uuid uuid, family_uuid uuid DEFAULT NULL, review_uuid uuid DEFAULT NULL)
RETURNS TABLE(campaign_id uuid, family_id uuid, family_duid bigint,
    submission_id uuid, review_id uuid, sequence bigint, stage text,
    base_stage text, decision text, entered boolean, carried numeric,
    marked numeric, baseline numeric, check_outcome text, observed numeric)
LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    WITH chosen AS (
        SELECT f.campaign_id AS campaign,f.id AS family
        FROM stewardship_family_campaign f
        WHERE (family_uuid IS NOT NULL OR review_uuid IS NOT NULL)
          AND f.id=coalesce(family_uuid,(SELECT r.family_id
              FROM stewardship_pledge_review r WHERE r.id=review_uuid))
        UNION ALL
        SELECT campaign_uuid,NULL::uuid WHERE family_uuid IS NULL AND review_uuid IS NULL
    ), scopes AS (
        -- Live answers, and the current Testing rehearsal's while they may
        -- be reviewed (0235): none while go-live deletes them. One Family
        -- has items of only one of the two (see the open check guard).
        SELECT c.campaign,c.family,'live'::text AS answers_mode,
            NULL::uuid AS answers_epoch
        FROM chosen c
        UNION ALL
        SELECT c.campaign,c.family,'test',k.rehearsal_epoch_id
        FROM chosen c
        JOIN stewardship_campaign_credentials k ON k.campaign_id=c.campaign
        WHERE k.rehearsal_epoch_id IS NOT NULL
          AND public.stewardship_answers_open_v1(k.rehearsal_epoch_id,c.campaign)
    )
    SELECT c.campaign,i.family_id,i.family_duid,i.submission_id,i.review_id,
        i.sequence,i.stage,i.base_stage,
        CASE WHEN i.base_stage<>'to_review' THEN r.decision::text END,
        i.base_stage='entered_by_hand',
        CASE WHEN i.base_stage='to_review'
                THEN (stewardship_pledge_answer_v1(s.answers,s.annual_pledge)
                    ->>'annual_pledge')::numeric
            WHEN r.decision='accepted_edited' THEN r.reviewed_annual_pledge
            ELSE (r.answer->>'annual_pledge')::numeric END,
        CASE WHEN i.base_stage='entered_by_hand' AND r.marked_pledge_known
                AND r.marked_pledge IS NOT NULL
            THEN r.marked_pledge ELSE i.baseline END,
        i.baseline,i.check_outcome,i.observed
    FROM scopes c
    CROSS JOIN LATERAL stewardship_pledge_stages_v2(
        c.campaign,c.answers_mode,c.answers_epoch,c.family) i
    JOIN stewardship_submission s ON s.id=i.submission_id
    LEFT JOIN stewardship_pledge_review r ON r.id=i.review_id
    WHERE c.campaign IS NOT NULL
      AND (campaign_uuid IS NULL OR c.campaign=campaign_uuid)
      AND i.stage<>'confirmed'
      AND (review_uuid IS NULL OR (i.base_stage<>'to_review' AND i.review_id=review_uuid))
$$;

ALTER FUNCTION public.stewardship_pledge_refresh_items_v2(uuid, uuid, uuid) SECURITY DEFINER;

-- A refresh's check of a To review pledge. Newest definition:
-- 0135_pledge_conflicts.sql.
CREATE OR REPLACE FUNCTION public.stewardship_pledge_open_check_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE
    item record; phase text; refreshed numeric; matches boolean;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Pledge open checks are immutable' USING ERRCODE='23514';
    END IF;
    SELECT lease.phase INTO phase FROM stewardship_source_current current_source
        JOIN stewardship_source_snapshot source ON source.id=current_source.snapshot_id
        JOIN stewardship_source_lease lease ON lease.owner_id=source.task_id
            AND lease.fence=source.source_fence
        WHERE current_source.singleton AND source.id=NEW.snapshot_id;
    IF NEW.actor_id IS NOT NULL
       OR NOT stewardship_response_source_owner_v1(NEW.snapshot_id)
       OR NEW.full_refresh IS DISTINCT FROM (phase='full')
    THEN RAISE EXCEPTION 'Pledge open checks require the promoting source worker'
        USING ERRCODE='23514'; END IF;
    -- A To review pledge, not Confirmed, at the Family's current response
    -- and the item's version (the definer selection above), of this
    -- response's own answers. The filter is defensive: a Family never has a
    -- live and a Testing pledge at once (live answers exist only in
    -- Production, Testing ones only in a draft campaign in Testing, and
    -- go-live deletes them). Open checks are keyed by snapshot and Family
    -- (0135's pledge_open_check_once), so a refresh of a Family with both
    -- at To review would fail; keying them per response would need a later
    -- migration.
    SELECT * INTO item FROM stewardship_pledge_refresh_items_v2(NULL,NEW.family_id,NULL) i
        WHERE i.submission_id=NEW.submission_id;
    IF item.family_id IS NULL OR item.base_stage IS DISTINCT FROM 'to_review'
       OR NEW.submission_id IS DISTINCT FROM item.submission_id
       OR NEW.item_version IS DISTINCT FROM item.sequence
    THEN RAISE EXCEPTION 'A pledge open check requires a To review pledge'
        USING ERRCODE='23514'; END IF;
    refreshed:=stewardship_pledge_upcoming_v1(NEW.snapshot_id,item.campaign_id,
        item.family_duid);
    IF refreshed IS NULL OR NEW.observed IS DISTINCT FROM refreshed THEN
        RAISE EXCEPTION 'A pledge open check requires the snapshot''s pledge'
            USING ERRCODE='23514';
    END IF;
    matches:=refreshed=item.carried;
    IF matches IS NULL OR matches IS DISTINCT FROM (NEW.outcome='confirmed')
       OR (NOT matches AND (refreshed=item.baseline)
           IS DISTINCT FROM (NEW.outcome='unchanged'))
    THEN RAISE EXCEPTION 'A pledge open check differs from its evidence'
        USING ERRCODE='23514'; END IF;
    NEW.created_at:=statement_timestamp();
    RETURN NEW;
END $$;

-- How many decisions the live pledges have, which the report figures are
-- made for. Newest definition: 0185_series_in_force.sql.
CREATE OR REPLACE FUNCTION public.stewardship_pledge_review_watermark_v1(campaign_uuid uuid)
RETURNS bigint
LANGUAGE plpgsql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF session_user NOT IN ('pk_stewardship_web','pk_stewardship_worker','pk_stewardship_scheduler')
       AND NOT pg_has_role(session_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE') THEN
        RAISE EXCEPTION 'Only the web, worker and scheduler logins read the pledge review watermark'
            USING ERRCODE='42501';
    END IF;
    -- Every review row of the campaign's live pledges: those rows are never
    -- changed or removed, so the count only grows (#2202). A decision on a
    -- Testing pledge changes no live figure, and go-live deletes it.
    RETURN (SELECT count(*) FROM public.stewardship_pledge_review r
        JOIN public.stewardship_submission s ON s.id=r.submission_id AND s.mode='live'
        JOIN public.stewardship_family_campaign f ON f.id=r.family_id
        WHERE f.campaign_id=campaign_uuid);
END $$;

ALTER FUNCTION public.stewardship_pledge_review_watermark_v1(uuid) SECURITY DEFINER;

-- Financial stewardship's and Pledges' rows in one answers scope: a pledge's
-- Edit in force counts in Testing as it does live. Newest definition:
-- 0234_testing_pledge_reads.sql.
CREATE OR REPLACE FUNCTION public.stewardship_financial_report_v2(
    -- A NULL page number returns the complete, unpaged result. The caller owns
    -- the page size and must state it, so its paging arithmetic cannot drift
    -- from the rows returned here; it is ignored for a complete result.
    campaign_uuid uuid, parameters jsonb, answers_mode text, answers_epoch uuid,
    page_number integer, page_size integer
) RETURNS jsonb LANGUAGE plpgsql STABLE
-- JIT compilation costs seconds per call at parish size and saves nothing
-- here, as in the directory report. search_path stays first so the proconfig
-- order matches an ALTER FUNCTION ... SET jit TO off on an installed database.
SET search_path TO pg_catalog,public,pg_temp
SET jit TO off AS $$
DECLARE f jsonb:=parameters->'filters'; proof jsonb:=parameters->'proof';
    answer jsonb; bad boolean;
    -- Whether the dates are days in the viewer's browser zone (#558), and
    -- each date's bound there: From is the instant its day begins, Through
    -- the instant the next day begins (exclusive).
    zoned boolean:=false; first_from timestamptz; first_before timestamptz;
    latest_from timestamptz; latest_before timestamptz;
    money_text constant text:='^(0|[1-9][0-9]{0,8})(\.[0-9]{2})?$';
    -- Canonical lowercase text, so identities compare without a fallible cast.
    uuid_text constant text:='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$';
BEGIN
    -- Each step relies only on what an earlier statement established. PL/pgSQL
    -- runs statements in order, which SQL does not promise for the terms of one
    -- condition: a container operator or a cast placed beside its own guard could
    -- run first and fail with its own error, echoing a filter value, instead of
    -- this closed refusal. An undecidable step refuses.
    bad:=jsonb_typeof(parameters) IS DISTINCT FROM 'object';
    IF NOT bad THEN
        bad:=coalesce(NOT parameters OPERATOR(pg_catalog.?&) ARRAY['filters','proof']
            OR parameters-ARRAY['filters','proof']<>'{}'::jsonb
            OR jsonb_typeof(f) IS DISTINCT FROM 'object'
            OR jsonb_typeof(proof) NOT IN ('null','object')
            OR (page_number IS NOT NULL AND page_number NOT BETWEEN 1 AND 10000)
            OR (page_number IS NOT NULL
                AND (page_size IS NULL OR page_size NOT BETWEEN 1 AND 200)),true);
    END IF;
    IF NOT bad AND jsonb_typeof(proof)='object' THEN
        bad:=coalesce(NOT proof OPERATOR(pg_catalog.?&) ARRAY['snapshot','configuration']
            OR proof-ARRAY['snapshot','configuration']<>'{}'::jsonb
            OR jsonb_typeof(proof->'snapshot') IS DISTINCT FROM 'string'
            OR jsonb_typeof(proof->'configuration') IS DISTINCT FROM 'string'
            OR NOT proof->>'snapshot' ~ uuid_text
            OR NOT proof->>'configuration' ~ uuid_text,true);
    END IF;
    IF NOT bad THEN
        bad:=coalesce(NOT f OPERATOR(pg_catalog.?&) ARRAY['search','active','first_start','first_end',
                'latest_start','latest_end','pledge_min','pledge_max','amount',
                'frequency','share','sort']
            OR f-ARRAY['search','active','first_start','first_end','latest_start',
                'latest_end','pledge_min','pledge_max','amount','frequency','share',
                'sort','zone']<>'{}'::jsonb
            OR EXISTS(SELECT 1 FROM jsonb_each(f) WHERE jsonb_typeof(value)<>'string')
            OR length(f->>'search')>200
            OR (f->>'share' NOT IN ('any','none') AND NOT f->>'share' ~ uuid_text)
            OR f->>'active' NOT IN ('any','active','inactive','unavailable')
            OR f->>'amount' NOT IN ('any','zero','nonzero','cannot_give')
            OR f->>'frequency'
                NOT IN ('any','none','weekly','monthly','quarterly','annual')
            OR f->>'sort'
                NOT IN ('name','name_desc','newest','oldest','pledge','pledge_desc',
                    'duid','duid_desc')
            OR EXISTS(SELECT 1 FROM jsonb_each_text(f) d
                WHERE d.key IN ('first_start','first_end','latest_start','latest_end')
                  AND d.value<>'' AND (NOT d.value ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
                      OR NOT pg_input_is_valid(d.value,'date')))
            OR EXISTS(SELECT 1 FROM jsonb_each_text(f) d
                WHERE d.key IN ('pledge_min','pledge_max') AND d.value<>''
                  AND NOT d.value ~ money_text),true);
    END IF;
    IF NOT bad THEN
        -- Ranges, once every bound is known to be well formed. An absent bound
        -- becomes NULL, so no term here depends on another to be safe.
        bad:=coalesce(nullif(f->>'first_start','')>nullif(f->>'first_end',''),false)
            OR coalesce(nullif(f->>'latest_start','')>nullif(f->>'latest_end',''),false)
            OR coalesce(nullif(f->>'pledge_min','')::numeric
                >nullif(f->>'pledge_max','')::numeric,false);
    END IF;
    IF NOT bad AND f OPERATOR(pg_catalog.?) 'zone' THEN
        -- Days are the viewer's browser zone (#558): one is required with a
        -- date and is always one the server's time zone catalog knows.
        -- Filters without the key, from a release before migration 0110,
        -- keep the campaign-zone days.
        bad:=coalesce((f->>'first_start'<>'' OR f->>'first_end'<>''
                OR f->>'latest_start'<>'' OR f->>'latest_end'<>'')
                AND f->>'zone'='',true)
            OR coalesce(f->>'zone'<>'' AND NOT EXISTS(SELECT 1 FROM pg_timezone_names
                WHERE name=stewardship_timezone_name_v1(f->>'zone')),true);
        zoned:=true;
    END IF;
    IF bad THEN
        RAISE EXCEPTION 'Invalid financial report parameters' USING ERRCODE='23514';
    END IF;
    IF zoned THEN
        -- Each bound once per call, never per row; a daylight-saving day is
        -- 23 or 25 hours long.
        first_from:=CASE WHEN f->>'first_start'<>'' THEN
            stewardship_browser_day_start_v1((f->>'first_start')::date,f->>'zone') END;
        first_before:=CASE WHEN f->>'first_end'<>'' THEN
            stewardship_browser_day_start_v1((f->>'first_end')::date+1,f->>'zone') END;
        latest_from:=CASE WHEN f->>'latest_start'<>'' THEN
            stewardship_browser_day_start_v1((f->>'latest_start')::date,f->>'zone') END;
        latest_before:=CASE WHEN f->>'latest_end'<>'' THEN
            stewardship_browser_day_start_v1((f->>'latest_end')::date+1,f->>'zone') END;
    END IF;

WITH selected AS MATERIALIZED (
    -- The campaign configuration row the proof names. It is not a submission's
    -- applied configuration version, which the response rows carry below.
    SELECT c.id,cc.id AS active_configuration_id,cc.name,cc.timezone,cc.values,
        CASE WHEN c.state='archived' THEN k.source_snapshot_id
             ELSE sc.snapshot_id END AS source_id
    FROM stewardship_campaign c
    JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id
    LEFT JOIN stewardship_campaign_credentials k ON k.campaign_id=c.id
    LEFT JOIN stewardship_source_current sc ON sc.singleton
    WHERE c.id=campaign_uuid
), source AS MATERIALIZED (
    SELECT x.*,s.generation AS source_generation,s.promoted_at AS source_as_of,
        statement_timestamp() AS observed_at,
        -- Source money is shown only with a completeness proof of exactly the
        -- snapshot and configuration selected above; any other proof withholds.
        CASE WHEN v.proven
            AND pg_input_is_valid(s.cursor->'load'->>'giving_as_of_date','date')
            THEN (s.cursor->'load'->>'giving_as_of_date')::date END AS giving_through,
        CASE WHEN v.proven THEN s.cursor->>'full_started_at' END AS giving_observed_at
    FROM selected x JOIN stewardship_source_snapshot s ON s.id=x.source_id
    CROSS JOIN LATERAL (SELECT coalesce(
        proof->>'snapshot'=x.source_id::text
        AND proof->>'configuration'=x.active_configuration_id::text,false)
        AS proven) v
    WHERE s.state='promoted' AND s.compacted_at IS NULL
        AND x.values->'modules' OPERATOR(pg_catalog.?) 'financial'
), edits AS MATERIALIZED (
    -- Each Family's pledge Edit in force (#2196): its latest pledge review
    -- row, when the selection that places Pledges' stages (0181's
    -- stewardship_pledge_review_states_v1) holds it in force and its
    -- decision is Accepted (edited). Entered by hand and the undo of a
    -- terminal step carry that decision with its values, so they count
    -- too; Back to review of a decision, Accept, Ignore and a newer,
    -- different pledge answer from the Family leave none.
    SELECT k.family_id,v.reviewed_annual_pledge,v.reviewed_frequency,v.reviewed_shares
    FROM source x
    -- Only Edits of answers in the scope read.
    CROSS JOIN LATERAL stewardship_pledge_review_states_v2(
        x.id,answers_mode,answers_epoch,NULL) k
    JOIN stewardship_pledge_review v ON v.id=k.review_id
    WHERE k.in_force AND v.decision='accepted_edited'
), responses AS MATERIALIZED (
    -- The pledge in force (#2196): an Edit's amount, frequency and share
    -- methods while it is in force, else the Family's own answer. An
    -- edited pledge reads as the reviewed Family form shows it (0181's
    -- selection, rule 1): above zero the reviewer's frequency, and the
    -- reviewer's share methods where the Edit changed them, else the
    -- Family's own; a zero pledge no frequency and no share methods, with
    -- the Family's own Cannot contribute answer. The Family's own parts are
    -- read as 0181's rule reads them (stewardship_pledge_answer_v1), so an
    -- answer without share methods carries none. Every filter, sort and
    -- summary below reads these.
    SELECT s.id,s.submitted_at,s.family_version,
        coalesce(e.reviewed_annual_pledge,s.annual_pledge) AS annual_pledge,
        s.configuration_id,
        i.family_duid,first.submitted_at AS first_submitted_at,
        CASE WHEN e.family_id IS NULL THEN s.answers->'financial'
            ELSE s.answers->'financial'||jsonb_build_object(
                'frequency',CASE WHEN e.reviewed_annual_pledge>0
                    THEN coalesce(e.reviewed_frequency,'') ELSE '' END,
                'cannot_give',CASE WHEN e.reviewed_annual_pledge>0 THEN 'false'::jsonb
                    ELSE stewardship_pledge_answer_v1(s.answers,s.annual_pledge)->'cannot_give'
                    END,
                'shares',CASE WHEN e.reviewed_annual_pledge>0
                    THEN coalesce(e.reviewed_shares,
                        stewardship_pledge_answer_v1(s.answers,s.annual_pledge)->'shares')
                    ELSE '{}'::jsonb END) END AS financial,
        -- The Family's own answer beside an Edit in force (NULL without
        -- one), from its current response: the page's Edited marker words
        -- it, and Pledges and the Family hub show it in the Family's
        -- answer's place, as they did before 0182. After a reviewed form
        -- sent the edited pledge back as shown, that answer is the edited
        -- pledge.
        CASE WHEN e.family_id IS NOT NULL THEN jsonb_build_object(
            'annual_pledge',s.annual_pledge::numeric(24,2)::text,
            'frequency',nullif(s.answers->'financial'->>'frequency',''),
            'cannot_give',coalesce(s.answers->'financial'->'cannot_give'='true'::jsonb,false),
            'shares',s.answers->'financial'->'shares') END AS family_answer,
        coalesce(nullif(btrim(p.canonical::jsonb->>'lastName'),''),
            nullif(btrim(p.canonical::jsonb->>'mailingName'),''),
            nullif(btrim(concat_ws(' ',
                nullif(btrim(p.canonical::jsonb->>'firstName'),''),
                nullif(btrim(p.canonical::jsonb->>'lastName'),''))),''),
            -- No name (NULL) for a Family the data no longer has: the page
            -- shows its ParishSoft status badge alone, and it sorts after
            -- the names (#1216). A present Family without a usable name
            -- reads so.
            CASE WHEN p.id IS NOT NULL THEN 'Name not recorded in ParishSoft' END) AS family_name,
        -- The surname that leads the shown name, as Python names it
        -- (migration 0045's shared functions); family_name above keeps its
        -- own trim for the returned rows.
        stewardship_family_surname_v1(p.canonical::jsonb,
            CASE WHEN p.id IS NOT NULL THEN 'Name not recorded in ParishSoft' END) AS surname,
        -- Whether surname is the Family's own lastName, not a stand-in for
        -- a blank one (family_names.family_last_name): without one, the
        -- heads' own surnames lead the shown name (#2320).
        stewardship_family_last_name_v1(p.canonical::jsonb)<>'' AS surname_recorded,
        -- Whether the Family is still one of the campaign's Families (NULL
        -- when it is not in the data), for its status badge and the Active
        -- filter (#1393): its portal_eligible, the eligibility the Response
        -- dashboard counts (#2335). Under a Families rule that is "matches
        -- the rule"; under the legacy rule, ParishSoft's active and
        -- registered at the parish.
        CASE WHEN jsonb_typeof(p.canonical::jsonb->'portal_eligible')='boolean'
            THEN (p.canonical::jsonb->'portal_eligible')::boolean END AS active,
        CASE WHEN jsonb_typeof(p.canonical::jsonb->'active_head_duids')='array'
            THEN p.canonical::jsonb->'active_head_duids' END AS head_duids,
        -- Whether Staff entered this effective response for the Family
        -- through Open form (#529, #794): a yes or no, never who.
        s.entered_by_id IS NOT NULL AS staff_entered
    FROM source x
    JOIN stewardship_family_campaign i ON i.campaign_id=x.id
    -- One answers scope (0234): the Family's effective live response, or its
    -- latest and first responses in one Testing rehearsal, each looked up
    -- per Family by its key. As plain joins the planner took the scoped
    -- responses for one row and rescanned the Families once per response:
    -- quadratic in the campaign's Families (#3151). LIMIT 1 (the key is
    -- unique) keeps each lookup from being flattened back into that join.
    JOIN LATERAL (SELECT s.* FROM stewardship_submission s
        WHERE s.id=CASE WHEN answers_mode='live'
                THEN i.effective_submission_id
                ELSE (SELECT t.id FROM stewardship_submission t
                    WHERE t.family_id=i.id AND t.campaign_id=x.id AND t.mode=answers_mode
                        AND t.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
                    ORDER BY t.family_version DESC LIMIT 1) END
            AND s.mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
            AND s.campaign_id=x.id AND s.answers OPERATOR(pg_catalog.?) 'financial'
        LIMIT 1) s ON true
    JOIN LATERAL (SELECT first.submitted_at FROM stewardship_submission first
        WHERE first.id=CASE WHEN answers_mode='live'
                THEN i.first_live_submission_id
                ELSE (SELECT t.id FROM stewardship_submission t
                    WHERE t.family_id=i.id AND t.campaign_id=x.id AND t.mode=answers_mode
                        AND t.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
                    ORDER BY t.family_version LIMIT 1) END
        LIMIT 1) first ON true
    LEFT JOIN stewardship_snapshot_family m
        ON m.snapshot_id=x.source_id AND m.source_key=i.family_duid::text
    LEFT JOIN stewardship_source_family p ON p.id=m.payload_id
    LEFT JOIN edits e ON e.family_id=i.id
), head_names AS MATERIALIZED (
    -- Each Family's active heads as the shown name lists them, in DUID order
    -- (stewardship_family_head_part_v1), so search and sort match what the
    -- page shows (#960). One set-based join over every head, as in the
    -- directory selection, skipped when neither a search nor a name sort
    -- reads the name.
    SELECT r.family_duid,array_agg(
            stewardship_family_head_part_v1(sm.canonical::jsonb,r.surname)
            ORDER BY h.head::bigint) AS parts
    FROM responses r CROSS JOIN source x
    CROSS JOIN LATERAL jsonb_array_elements_text(r.head_duids) h(head)
    JOIN stewardship_snapshot_member mm
        ON mm.snapshot_id=x.source_id AND mm.source_key=h.head
    JOIN stewardship_source_member sm ON sm.id=mm.payload_id
    WHERE f->>'search'<>'' OR f->>'sort' IN ('name','name_desc')
    GROUP BY r.family_duid
), named AS MATERIALIZED (
    -- "Surname, A and B" (family_names.family_heads_name).
    SELECT r.*,stewardship_family_heads_name_v2(r.surname,r.surname_recorded,n.parts)
        AS display_name
    FROM responses r LEFT JOIN head_names n ON n.family_duid=r.family_duid
), filtered AS MATERIALIZED (
    SELECT r.*,nullif(r.financial->>'frequency','') AS frequency
    FROM named r CROSS JOIN source x
    -- Search matches the shown name, which names every head's surname,
    -- and the Family surname (or its stand-in), which it may not (#2320).
    WHERE (f->>'search'='' OR position(lower(f->>'search') IN lower(r.display_name))>0
            OR position(lower(f->>'search') IN lower(r.surname))>0
            OR position(f->>'search' IN r.family_duid::text)>0)
        AND (f->>'active'='any' OR (f->>'active'='active' AND r.active IS TRUE)
            OR (f->>'active'='inactive' AND r.active IS FALSE)
            OR (f->>'active'='unavailable' AND r.active IS NULL))
        -- Zoned (#558): from local midnight of the From day to local midnight
        -- after the Through day, in the viewer's zone. Otherwise the
        -- campaign-zone days, unchanged.
        AND (f->>'first_start'='' OR CASE WHEN zoned THEN r.first_submitted_at>=first_from
            ELSE (r.first_submitted_at AT TIME ZONE stewardship_timezone_name_v1(x.timezone))::date
            >=nullif(f->>'first_start','')::date END)
        AND (f->>'first_end'='' OR CASE WHEN zoned THEN r.first_submitted_at<first_before
            ELSE (r.first_submitted_at AT TIME ZONE stewardship_timezone_name_v1(x.timezone))::date
            <=nullif(f->>'first_end','')::date END)
        AND (f->>'latest_start'='' OR CASE WHEN zoned THEN r.submitted_at>=latest_from
            ELSE (r.submitted_at AT TIME ZONE stewardship_timezone_name_v1(x.timezone))::date
            >=nullif(f->>'latest_start','')::date END)
        AND (f->>'latest_end'='' OR CASE WHEN zoned THEN r.submitted_at<latest_before
            ELSE (r.submitted_at AT TIME ZONE stewardship_timezone_name_v1(x.timezone))::date
            <=nullif(f->>'latest_end','')::date END)
        AND (f->>'pledge_min'='' OR r.annual_pledge>=nullif(f->>'pledge_min','')::numeric)
        AND (f->>'pledge_max'='' OR r.annual_pledge<=nullif(f->>'pledge_max','')::numeric)
        -- "Zero" and "No frequency" mean a Family that pledged nothing, not one
        -- that cannot contribute; that answer has its own filter and count.
        AND (f->>'amount'='any' OR (f->>'amount'='zero' AND r.annual_pledge=0
                AND r.financial->'cannot_give' IS DISTINCT FROM 'true'::jsonb)
            OR (f->>'amount'='nonzero' AND r.annual_pledge>0)
            -- "Cannot contribute financially" (a zero pledge with that answer).
            OR (f->>'amount'='cannot_give' AND r.financial->'cannot_give'='true'::jsonb))
        AND (f->>'frequency'='any'
            OR (f->>'frequency'='none' AND nullif(r.financial->>'frequency','') IS NULL
                AND r.financial->'cannot_give' IS DISTINCT FROM 'true'::jsonb)
            OR r.financial->>'frequency'=f->>'frequency')
        AND (f->>'share'='any'
            OR (f->>'share'='none' AND r.financial->'shares'='{}'::jsonb)
            OR r.financial->'shares' OPERATOR(pg_catalog.?) (f->>'share'))
), page AS MATERIALIZED (
    -- A name sort orders by surname, then the whole shown name, as the
    -- directory does; the Family DUID is unique here, so it ends every order.
    SELECT *,row_number() OVER (ORDER BY
        CASE WHEN f->>'sort'='name' THEN lower(surname) END,
        CASE WHEN f->>'sort'='name' THEN lower(display_name) END,
        CASE WHEN f->>'sort'='name_desc' THEN lower(surname) END DESC,
        CASE WHEN f->>'sort'='name_desc' THEN lower(display_name) END DESC,
        CASE WHEN f->>'sort'='newest' THEN submitted_at END DESC,
        CASE WHEN f->>'sort'='oldest' THEN submitted_at END,
        CASE WHEN f->>'sort'='pledge' THEN annual_pledge END,
        CASE WHEN f->>'sort'='pledge_desc' THEN annual_pledge END DESC,
        CASE WHEN f->>'sort'='duid' THEN family_duid END,
        CASE WHEN f->>'sort'='duid_desc' THEN family_duid END DESC,
        lower(surname),lower(display_name),family_duid) AS ordinal
    FROM filtered ORDER BY ordinal
    LIMIT CASE WHEN page_number IS NULL THEN NULL ELSE page_size END
    OFFSET CASE WHEN page_number IS NULL THEN 0 ELSE (page_number-1)*page_size END
), detail AS (
    SELECT r.ordinal,r.id,r.family_name,r.family_duid,r.active,r.submitted_at,
        r.first_submitted_at,r.family_version,r.staff_entered,
        -- Money crosses JSON only as canonical text: a JSON number would be
        -- parsed as a binary float and lose exactness.
        r.annual_pledge::numeric(24,2)::text AS annual_pledge,r.frequency,
        -- Responses recorded before this answer existed read as false.
        coalesce(r.financial->'cannot_give'='true'::jsonb,false) AS cannot_give,
        r.financial->'shares' AS shares,
        -- Whether an Edit is in force (#2196), and the Family's own answer
        -- beside it.
        r.family_answer IS NOT NULL AS edited,r.family_answer,
        -- Option wording is versioned with the configuration the Family saw; the
        -- application words it with the Family form's own rule.
        r.configuration_id,
        g.pledge_total::numeric(24,2)::text AS pledge_total,
        g.contribution_total::numeric(24,2)::text AS contribution_total
    FROM page r CROSS JOIN source x
    LEFT JOIN LATERAL (
        -- Unavailable, never zero, without a proven complete giving read. With
        -- one, a Family with no matching source row really does total zero.
        SELECT CASE WHEN x.giving_through IS NOT NULL THEN coalesce((
                SELECT sum((p.canonical::jsonb->>'amount')::numeric)
                FROM stewardship_snapshot_pledge m
                JOIN stewardship_source_pledge p ON p.id=m.payload_id
                WHERE m.snapshot_id=x.source_id AND p.family_key=r.family_duid::text
                    AND x.values->'financial'->'comparison_fund_duids'
                        OPERATOR(pg_catalog.@>) to_jsonb(p.fund_key::bigint)
                    AND (p.canonical::jsonb->>'effective_date')::date BETWEEN
                        (x.values->'financial'->>'comparison_start')::date
                        AND (x.values->'financial'->>'comparison_end')::date),0)
            END AS pledge_total,
            CASE WHEN x.giving_through IS NOT NULL THEN coalesce((
                SELECT sum((p.canonical::jsonb->>'amount')::numeric)
                FROM stewardship_snapshot_contribution m
                JOIN stewardship_source_contribution p ON p.id=m.payload_id
                WHERE m.snapshot_id=x.source_id AND p.family_key=r.family_duid::text
                    AND x.values->'financial'->'comparison_fund_duids'
                        OPERATOR(pg_catalog.@>) to_jsonb(p.fund_key::bigint)
                    AND (p.canonical::jsonb->>'effective_date')::date BETWEEN
                        (x.values->'financial'->>'comparison_start')::date
                        AND least((x.values->'financial'->>'comparison_end')::date,
                            x.giving_through)),0)
            END AS contribution_total
    ) g ON true
)
SELECT CASE WHEN NOT z.values->'modules' OPERATOR(pg_catalog.?) 'financial'
    THEN jsonb_build_object('disabled',true)
    WHEN x.id IS NULL THEN jsonb_build_object('unavailable',true)
    ELSE jsonb_build_object(
    'metadata',jsonb_build_object('id',x.id,'name',x.name,'timezone',x.timezone,
        'source_id',x.source_id,'source_generation',x.source_generation,
        'source_as_of',x.source_as_of,'observed_at',x.observed_at,
        'comparison_start',x.values->'financial'->>'comparison_start',
        'comparison_end',x.values->'financial'->>'comparison_end',
        'giving_through',x.giving_through,'giving_observed_at',x.giving_observed_at),
    'summary',(SELECT jsonb_build_object('families',count(*),
        'annual_total',coalesce(sum(annual_pledge),0)::numeric(24,2)::text,
        'frequencies',coalesce((SELECT jsonb_object_agg(k,n) FROM (
            SELECT coalesce(frequency,'none') AS k,count(*) AS n FROM filtered
            WHERE financial->'cannot_give' IS DISTINCT FROM 'true'::jsonb
            GROUP BY 1) d),'{}'::jsonb),
        'shares',coalesce((SELECT jsonb_object_agg(k,n) FROM (
            SELECT s.key AS k,count(*) AS n FROM filtered q
            CROSS JOIN LATERAL jsonb_object_keys(q.financial->'shares') s(key)
            GROUP BY 1) d),'{}'::jsonb),
        'no_share',count(*) FILTER (WHERE financial->'shares'='{}'::jsonb),
        'cannot_give',count(*) FILTER (WHERE financial->'cannot_give'='true'::jsonb))
        FROM filtered),
    'total',(SELECT count(*) FROM filtered),
    'rows',coalesce((SELECT jsonb_agg(to_jsonb(d)-'ordinal' ORDER BY ordinal)
        FROM detail d),'[]'::jsonb)) END
INTO answer FROM selected z LEFT JOIN source x ON true;
    RETURN answer;
END $$;

-- Whether a limitation decision still holds: no later response among the same
-- answers (live ones, or one rehearsal's) answers the other way. Newest
-- definition: 0126_information_limitation_review.sql.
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
          AND NOT stewardship_limitation_answer_v1(later.answers,r.kind,r.member_key))
$$;

-- A decision on a limitation. Newest definition:
-- 0158_ignored_note_optional.sql.
CREATE OR REPLACE FUNCTION public.stewardship_limitation_review_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE family stewardship_family_campaign%ROWTYPE;
        response stewardship_submission%ROWTYPE;
        latest stewardship_limitation_review%ROWTYPE; state text;
        effective uuid; decisions bigint;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Limitation reviews are immutable' USING ERRCODE='23514';
    END IF;
    -- The work order first, as every writer takes it (the information
    -- revision guard does the same), then the Family's record, which
    -- orders this against its own submissions: they change its effective
    -- response.
    PERFORM pg_advisory_xact_lock(736220,1);
    SELECT * INTO family FROM stewardship_family_campaign WHERE id=NEW.family_id
        FOR NO KEY UPDATE;
    SELECT * INTO response FROM stewardship_submission WHERE id=NEW.submission_id;
    -- The Family's current response among the answers this one belongs to:
    -- its effective live one, or its latest in the same Testing rehearsal.
    effective := CASE WHEN response.mode='test' THEN (
            SELECT t.id FROM stewardship_submission t
            WHERE t.family_id=family.id AND t.campaign_id=family.campaign_id
              AND t.mode=response.mode AND t.rehearsal_epoch_id=response.rehearsal_epoch_id
            ORDER BY t.family_version DESC LIMIT 1)
        ELSE family.effective_submission_id END;
    -- The latest decision among the same answers places this one; its number
    -- follows every decision on the answer, whatever answers they were made
    -- on (the unique key numbers them together).
    SELECT r.* INTO latest FROM stewardship_limitation_review r
        JOIN stewardship_submission d ON d.id=r.submission_id
            AND d.mode=response.mode
            AND d.rehearsal_epoch_id IS NOT DISTINCT FROM response.rehearsal_epoch_id
        WHERE r.family_id=NEW.family_id AND r.kind=NEW.kind AND r.member_key=NEW.member_key
        ORDER BY r.expected_version DESC LIMIT 1;
    SELECT coalesce(max(expected_version)+1,0) INTO decisions
        FROM stewardship_limitation_review
        WHERE family_id=NEW.family_id AND kind=NEW.kind AND member_key=NEW.member_key;
    -- The stage the decision in force gives; none in force is To review.
    state := CASE WHEN latest.id IS NULL OR latest.decision='none'
            OR NOT stewardship_limitation_in_force_v1(latest.id) THEN 'to_review'
        WHEN latest.decision='accepted' THEN 'to_handle'
        WHEN latest.decision='ignored' THEN 'ignored'
        ELSE 'handled' END;
    IF family.id IS NULL OR response.id IS NULL
       OR response.id IS DISTINCT FROM effective
       -- Answers that may be reviewed now (0235).
       OR NOT public.stewardship_answers_open_v1(response.rehearsal_epoch_id,
           response.campaign_id)
       OR response.family_id<>family.id
       OR response.campaign_id<>family.campaign_id
       OR NOT stewardship_export_authorized_v1(NEW.actor_id)
       OR NOT stewardship_export_admitted_v1(family.campaign_id,true)
       OR NEW.expected_version IS DISTINCT FROM decisions
       OR NEW.expected_version>=9223372036854775807 OR length(NEW.note)>2000
       OR NOT stewardship_limitation_answer_v1(response.answers,NEW.kind,NEW.member_key)
       -- In parentheses, so PL/pgSQL does not read CASE's THEN as the IF's.
       OR NOT (CASE state
           WHEN 'to_review' THEN NEW.decision IN ('accepted','ignored')
           WHEN 'to_handle' THEN NEW.decision IN ('none','handled')
           -- Reopening an Ignored answer takes an optional note (#1889).
           WHEN 'ignored' THEN NEW.decision='none'
           -- Handled's undo (#1840) keeps the Accept: To handle again.
           WHEN 'handled' THEN NEW.decision='accepted' AND NEW.note ~ '\S'
           ELSE false END)
    THEN RAISE EXCEPTION 'Limitation review lacks current authority, version or state'
        USING ERRCODE='23514'; END IF;
    -- Attribution time is database-owned.
    NEW.created_at:=statement_timestamp();
    RETURN NEW;
END $$;

-- Limitations' rows in one answers scope. Newest definition:
-- 0234_testing_pledge_reads.sql.
CREATE OR REPLACE FUNCTION public.stewardship_limitations_report_v3(
    campaign_uuid uuid, parameters jsonb, answers_mode text, answers_epoch uuid
)
RETURNS jsonb LANGUAGE plpgsql STABLE
-- JIT off, as in every report function (#277).
SET search_path TO pg_catalog,public,pg_temp
SET jit TO off AS $$
DECLARE answer jsonb; bad boolean;
BEGIN
    -- Statements run in order, so each check relies only on earlier ones.
    bad:=jsonb_typeof(parameters) IS DISTINCT FROM 'object';
    IF NOT bad THEN
        bad:=coalesce(NOT parameters OPERATOR(pg_catalog.?&) ARRAY['search','show']
            OR parameters-ARRAY['search','show']<>'{}'::jsonb
            OR jsonb_typeof(parameters->'search') IS DISTINCT FROM 'string'
            OR jsonb_typeof(parameters->'show') IS DISTINCT FROM 'string',true);
    END IF;
    IF NOT bad THEN
        bad:=coalesce(length(parameters->>'search')>200
            OR parameters->>'show' NOT IN ('any','cannot_serve','cannot_attend'),true);
    END IF;
    IF bad THEN
        RAISE EXCEPTION 'Invalid limitations report parameters' USING ERRCODE='23514';
    END IF;
WITH selected AS MATERIALIZED (
    SELECT c.id,cc.name,cc.values,sc.snapshot_id AS source_id
    FROM stewardship_campaign c
    JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id
    LEFT JOIN stewardship_source_current sc ON sc.singleton
    WHERE c.id=campaign_uuid
), responses AS MATERIALIZED (
    SELECT s.id,s.submitted_at,s.answers,i.family_duid,i.id AS family_campaign_id,
        coalesce(nullif(btrim(p.canonical::jsonb->>'lastName'),''),
            nullif(btrim(p.canonical::jsonb->>'mailingName'),''),
            -- No name (NULL) for a Family the data no longer has: the page
            -- shows its ParishSoft status badge alone (#1216). A present
            -- Family without a usable name reads so.
            CASE WHEN p.id IS NOT NULL THEN 'Name not recorded in ParishSoft' END) AS family_name
    FROM selected x
    JOIN stewardship_family_campaign i ON i.campaign_id=x.id
    -- One answers scope (0234): the Family's effective live response, or its
    -- latest response in one Testing rehearsal, looked up per Family by its
    -- key. As a plain join the planner took the scoped responses for one
    -- row and rescanned the Families once per response: quadratic in the
    -- campaign's Families, on every Admin page through the menu's counts
    -- (#3151). LIMIT 1 (the key is unique) keeps the lookup from being
    -- flattened back into that join.
    JOIN LATERAL (SELECT s.id,s.submitted_at,s.answers FROM stewardship_submission s
        WHERE s.id=CASE WHEN answers_mode='live'
                THEN i.effective_submission_id
                ELSE (SELECT t.id FROM stewardship_submission t
                    WHERE t.family_id=i.id AND t.campaign_id=x.id AND t.mode=answers_mode
                        AND t.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
                    ORDER BY t.family_version DESC LIMIT 1) END
            AND s.mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
            AND s.campaign_id=x.id
        LIMIT 1) s ON true
    LEFT JOIN stewardship_snapshot_family m
        ON m.snapshot_id=x.source_id AND m.source_key=i.family_duid::text
    LEFT JOIN stewardship_source_family p ON p.id=m.payload_id
), members AS MATERIALIZED (
    SELECT r.family_duid,r.family_name,r.submitted_at,g.grp,e.key AS member_key,
        r.id AS submission_id,r.family_campaign_id,
        CASE g.grp WHEN 'members' THEN 'member' ELSE 'proposed_member' END AS kind,
        -- The Family's own corrected name first, then the parish record.
        coalesce(nullif(btrim(concat_ws(' ',
                nullif(btrim(r.answers->g.grp->e.key->>'first_name'),''),
                nullif(btrim(r.answers->g.grp->e.key->>'last_name'),''))),''),
            nullif(btrim(concat_ws(' ',
                nullif(btrim(sm.canonical::jsonb->>'firstName'),''),
                nullif(btrim(sm.canonical::jsonb->>'lastName'),''))),''),
            'Unavailable name') AS member_name
    FROM responses r
    CROSS JOIN LATERAL (VALUES ('members'),('proposed_members')) g(grp)
    CROSS JOIN LATERAL jsonb_each(coalesce(r.answers->'service'->g.grp,'{}'::jsonb)) e
    CROSS JOIN selected x
    LEFT JOIN stewardship_snapshot_member mm
        ON g.grp='members' AND mm.snapshot_id=x.source_id AND mm.source_key=e.key
    LEFT JOIN stewardship_source_member sm ON sm.id=mm.payload_id
    WHERE e.value->'cannot_serve'='true'::jsonb
      AND parameters->>'show' IN ('any','cannot_serve')
), matching_members AS MATERIALIZED (
    SELECT * FROM members q
    WHERE parameters->>'search'=''
       OR position(lower(parameters->>'search') IN lower(q.member_name))>0
       OR position(lower(parameters->>'search') IN lower(q.family_name))>0
       OR position(parameters->>'search' IN q.family_duid::text)>0
), families AS MATERIALIZED (
    SELECT r.family_duid,r.family_name,r.submitted_at,r.id AS submission_id,
        r.family_campaign_id,'family'::text AS kind,''::text AS member_key
    FROM responses r
    WHERE r.answers->'cannot_attend'='true'::jsonb
      AND parameters->>'show' IN ('any','cannot_attend')
      AND (parameters->>'search'=''
            OR position(lower(parameters->>'search') IN lower(r.family_name))>0
            OR position(parameters->>'search' IN r.family_duid::text)>0)
), reviewed AS MATERIALIZED (
    -- Each listed answer's latest decision (the review pipeline, #1685).
    SELECT a.family_campaign_id,a.kind,a.member_key,
        v.decision,v.created_at AS decided_at,v.note,
        coalesce(u.email,'Former portal user') AS decided_by,
        stewardship_limitation_in_force_v1(v.id) AS in_force
    FROM (SELECT family_campaign_id,kind,member_key FROM matching_members
          UNION ALL SELECT family_campaign_id,kind,member_key FROM families) a
    JOIN LATERAL (SELECT lr.* FROM stewardship_limitation_review lr
        -- Only a decision on an answer in the scope read (0234).
        JOIN stewardship_submission es ON es.id=lr.submission_id
            AND es.mode=answers_mode AND es.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
        WHERE lr.family_id=a.family_campaign_id AND lr.kind=a.kind
          AND lr.member_key=a.member_key
        ORDER BY lr.expected_version DESC LIMIT 1) v ON true
    LEFT JOIN stewardship_portal_user u ON u.id=v.actor_id
)
SELECT CASE WHEN x.id IS NULL THEN jsonb_build_object('unavailable',true)
    ELSE jsonb_build_object(
    'metadata',jsonb_build_object('id',x.id,'name',x.name,'source_id',x.source_id),
    'summary',jsonb_build_object(
        'cannot_serve',(SELECT count(*) FROM matching_members),
        'cannot_attend',(SELECT count(*) FROM families)),
    'members',coalesce((SELECT jsonb_agg(jsonb_build_object(
            'family_name',q.family_name,'family_duid',q.family_duid,
            'member_name',q.member_name,'proposed',q.grp='proposed_members',
            'member_duid',CASE WHEN q.grp='members' AND q.member_key ~ '^[0-9]{1,18}$'
                THEN q.member_key::bigint END,
            'cannot_serve',true,'submitted_at',q.submitted_at,
            'kind',q.kind,'member_key',q.member_key,
            'family_campaign_id',q.family_campaign_id,'submission_id',q.submission_id,
            -- Every decision on the answer counts, as its guard numbers them.
            'version',(SELECT coalesce(max(n.expected_version)+1,0)
                FROM stewardship_limitation_review n
                WHERE n.family_id=q.family_campaign_id AND n.kind=q.kind
                  AND n.member_key=q.member_key),'decision',v.decision,
            'in_force',coalesce(v.in_force,false),'decided_by',v.decided_by,
            'decided_at',v.decided_at,'note',v.note)
        ORDER BY lower(q.family_name),q.family_duid,lower(q.member_name),q.member_key)
        FROM matching_members q LEFT JOIN reviewed v
            ON v.family_campaign_id=q.family_campaign_id AND v.kind=q.kind
           AND v.member_key=q.member_key),'[]'::jsonb),
    'families',coalesce((SELECT jsonb_agg(jsonb_build_object(
            'family_name',f.family_name,'family_duid',f.family_duid,
            'submitted_at',f.submitted_at,'kind',f.kind,'member_key',f.member_key,
            'family_campaign_id',f.family_campaign_id,'submission_id',f.submission_id,
            'version',(SELECT coalesce(max(n.expected_version)+1,0)
                FROM stewardship_limitation_review n
                WHERE n.family_id=f.family_campaign_id AND n.kind=f.kind
                  AND n.member_key=f.member_key),'decision',v.decision,
            'in_force',coalesce(v.in_force,false),'decided_by',v.decided_by,
            'decided_at',v.decided_at,'note',v.note)
        ORDER BY lower(f.family_name),f.family_duid)
        FROM families f LEFT JOIN reviewed v
            ON v.family_campaign_id=f.family_campaign_id AND v.kind=f.kind
           AND v.member_key=f.member_key),'[]'::jsonb)) END
INTO answer FROM (SELECT 1) one LEFT JOIN selected x ON true;
    RETURN answer;
END $$;

-- The live limitations, as before; one body reads both, so a decision on a
-- Testing answer never shows on a live one.
CREATE OR REPLACE FUNCTION public.stewardship_limitations_report_v2(campaign_uuid uuid, parameters jsonb)
RETURNS jsonb LANGUAGE plpgsql STABLE
-- JIT off, as in every report function (#277).
SET search_path TO pg_catalog,public,pg_temp
SET jit TO off AS $$
BEGIN
    RETURN public.stewardship_limitations_report_v3(campaign_uuid,parameters,'live',NULL);
END $$;

-- What a submission's own records may be: a Testing submission makes an
-- Additional information request as a live one does. Newest definition:
-- 0170_parish_added_shown.sql.
CREATE OR REPLACE FUNCTION public.stewardship_response_derived_guard_v1() RETURNS trigger
    LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    response public.stewardship_submission;
    predecessor public.stewardship_proposed_change;
    source_field jsonb;
    expected_baseline jsonb;
    carries_intent boolean;
    submitted_key text;
    baseline_key text;
    current_key text;
    expected_execution text;
    expected_submitted jsonb;
    expected_handling text;
    active_base boolean;
BEGIN
    IF TG_OP='DELETE' THEN
        SELECT * INTO response FROM public.stewardship_submission WHERE id=OLD.submission_id;
        IF TG_TABLE_NAME='stewardship_submission_receipt'
           AND to_jsonb(OLD)->>'outbox_id' IS NOT NULL
           AND NOT public.stewardship_cleanup_effect_v1('submission_receipts',OLD.id)
        THEN RAISE EXCEPTION 'Receipt deliveries require journaled cleanup' USING ERRCODE='23514'; END IF;
        IF FOUND AND public.stewardship_test_response_cleanup_v1(response.mode,response.rehearsal_epoch_id) THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION 'Response detail deletion requires its retention owner' USING ERRCODE='23514';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
        AND locktype='advisory' AND classid=736220 AND objid=1 AND objsubid=2
        AND mode='ExclusiveLock' AND granted) THEN
        RAISE EXCEPTION 'Response detail requires ordered admission' USING ERRCODE='23514';
    END IF;
    IF TG_TABLE_NAME <> 'stewardship_proposed_change' OR TG_OP='INSERT' THEN
        SELECT * INTO response FROM public.stewardship_submission WHERE id=NEW.submission_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Response detail has no immutable parent' USING ERRCODE='23514';
        END IF;
    END IF;
    IF TG_TABLE_NAME='stewardship_submission_receipt' THEN
        IF TG_OP <> 'INSERT' THEN
            RAISE EXCEPTION 'Receipt intent is immutable' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_TABLE_NAME='stewardship_proposed_change' THEN
        IF TG_OP='INSERT' THEN
            IF NEW.entity_kind='member' AND NEW.field IN (
                'prefix','first_name','middle_name','last_name','suffix','nickname','maiden_name',
                'birth_date','gender','email','home_phone','mobile_phone','work_phone','marital_status','language',
                'moved_household','deceased_status','death_date')
               AND (response.answers->'members') OPERATOR(pg_catalog.?) NEW.entity_key
               AND (response.answers#>ARRAY['members',NEW.entity_key]) OPERATOR(pg_catalog.?) NEW.field THEN
                expected_submitted := response.answers#>ARRAY['members',NEW.entity_key,NEW.field];
                IF NEW.field='death_date' AND expected_submitted='null'::jsonb THEN
                    RAISE EXCEPTION 'Omitted terminal date cannot request source clearing' USING ERRCODE='23514';
                END IF;
                -- The live ParishSoft API test (#1596): a death date leaves
                -- the Member Active, so it is By hand with the deceased
                -- status, and no value can be cleared, so an answer that
                -- removes one (JSON null or "") is By hand too. The live
                -- gender test (#1603): a gender PUT is accepted but never
                -- changes the Member, so gender is By hand.
                expected_handling := CASE WHEN NEW.field IN ('prefix','suffix','gender','marital_status','moved_household','deceased_status','death_date')
                    OR expected_submitted IN ('null'::jsonb,'""'::jsonb)
                    THEN 'manual' ELSE 'api' END;
                source_field := public.stewardship_response_field_source_v1(
                    response.validation_source_id,response.family_id,NEW.entity_key,NEW.field);
            ELSIF NEW.entity_kind='proposed_member' AND NEW.field='new_member'
                  AND (response.answers->'proposed_members') OPERATOR(pg_catalog.?) NEW.entity_key THEN
                expected_submitted := response.answers#>ARRAY['proposed_members',NEW.entity_key];
                expected_handling := 'manual';
                source_field := jsonb_build_object('available',false,'value',NULL);
            ELSIF NEW.entity_kind='family' AND NEW.field IN ('home_address','mailing_address','email_opt_out') THEN
                expected_submitted := response.answers#>ARRAY['family',NEW.field];
                -- Family addresses cannot be read back from ParishSoft, so
                -- a write could not be confirmed: every Family field is By
                -- hand (#1596).
                expected_handling := 'manual';
                source_field := public.stewardship_response_household_source_v1(
                    response.validation_source_id,response.family_id,NEW.entity_key,NEW.field);
            ELSE
                RAISE EXCEPTION 'Proposal field has no admitted response owner' USING ERRCODE='23514';
            END IF;
            IF coalesce(NEW.submitted_value,'null'::jsonb) IS DISTINCT FROM expected_submitted
                OR NEW.actor_id IS DISTINCT FROM response.family_id
                OR NEW.current_source_id IS DISTINCT FROM response.validation_source_id
                OR NEW.handling IS DISTINCT FROM expected_handling THEN
                RAISE EXCEPTION 'Proposal differs from its immutable response' USING ERRCODE='23514';
            END IF;
            IF NEW.execution NOT IN ('pending','conflict') OR NEW.superseded_by_id IS NOT NULL THEN
                RAISE EXCEPTION 'New proposal cannot mint execution outcomes' USING ERRCODE='23514';
            END IF;
            IF source_field IS NULL OR source_field IS DISTINCT FROM
                jsonb_build_object('available',NEW.current_available,'value',NEW.current_value)
            THEN
                RAISE EXCEPTION 'Proposal comparison differs from its validation source' USING ERRCODE='23514';
            END IF;
            -- Terminal/date work may survive an intervening response that has
            -- no active source Member to display. Mirror the Family namespace
            -- and latest-record selection used by effective.proposal_index.
            -- So may an open change ParishSoft already holds that the Family
            -- answered again unchanged (strict phase order, #1895): it stays
            -- on its earlier response while each later census response gives
            -- its answer, the newest change for the field and still open.
            SELECT candidate.* INTO predecessor FROM public.stewardship_proposed_change candidate
            JOIN public.stewardship_submission earlier ON earlier.id=candidate.submission_id
            JOIN public.stewardship_submission prior ON prior.id=response.prior_submission_id
            WHERE earlier.family_id=response.family_id AND earlier.campaign_id=response.campaign_id
              AND earlier.mode=response.mode
              AND earlier.rehearsal_epoch_id IS NOT DISTINCT FROM response.rehearsal_epoch_id
              AND earlier.family_version<=prior.family_version
              AND (earlier.id=public.stewardship_response_census_anchor_v1(prior.id) OR (NEW.entity_kind='member'
                   AND NEW.field IN ('moved_household','deceased_status','death_date'))
                   -- A change the prior census response, drawn as the reviewed
                   -- form (#1705), showed and left as shown, the Family's answer or
                   -- a reviewer's Edit (#1909): it stays on its earlier response,
                   -- and effective.proposal_index finds it for the next response
                   -- (_shown_still_answered), so a response not drawn as the
                   -- reviewed form carries it or replaces it.
                   OR EXISTS (SELECT 1 FROM public.stewardship_submission shown_census
                       CROSS JOIN LATERAL jsonb_array_elements(shown_census.shown_items) shown
                       CROSS JOIN LATERAL (SELECT shown_census.answers #> CASE NEW.entity_kind
                             WHEN 'family' THEN ARRAY['family',NEW.field]
                             WHEN 'member' THEN ARRAY['members',NEW.entity_key,NEW.field]
                             ELSE ARRAY['proposed_members',NEW.entity_key] END AS value) given
                       WHERE shown_census.id=public.stewardship_response_census_anchor_v1(prior.id)
                         AND shown_census.reviewed_view
                         AND shown->>'stream'='census' AND shown->>'item'=candidate.id::text
                         AND candidate.execution NOT IN ('cancelled','superseded')
                         AND CASE shown->>'shown'
                             WHEN 'baseline' THEN true
                             WHEN 'family' THEN given.value IS NOT NULL
                                 AND public.stewardship_response_comparison_v1(NEW.field,given.value)
                                     IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(NEW.field,candidate.submitted_value)
                             WHEN 'reviewer' THEN given.value IS NOT NULL AND EXISTS (
                                 SELECT 1 FROM public.stewardship_proposal_review edit
                                 JOIN public.stewardship_proposed_change edited ON edited.id=edit.proposal_id
                                 JOIN public.stewardship_submission edited_response
                                     ON edited_response.id=edited.submission_id
                                 WHERE edit.id::text=shown->>'decision' AND edit.admin_value_set
                                   AND ROW(edited.entity_kind,edited.entity_key,edited.field)
                                       =ROW(candidate.entity_kind,candidate.entity_key,candidate.field)
                                   AND edited_response.family_id=shown_census.family_id
                                   AND public.stewardship_response_comparison_v1(NEW.field,edit.admin_value)
                                       IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(NEW.field,given.value))
                             ELSE false END)
                   OR candidate.id=(SELECT newest.id FROM (
                           SELECT kept.id, kept.execution, kept.submitted_value
                           FROM public.stewardship_proposed_change kept
                           JOIN public.stewardship_submission kept_response ON kept_response.id=kept.submission_id
                           JOIN public.stewardship_submission kept_prior ON kept_prior.id=prior.id
                           WHERE kept_response.family_id=kept_prior.family_id
                             AND kept_response.campaign_id=kept_prior.campaign_id
                             AND kept_response.mode=kept_prior.mode
                             AND kept_response.rehearsal_epoch_id IS NOT DISTINCT FROM kept_prior.rehearsal_epoch_id
                             AND kept_response.family_version<=kept_prior.family_version
                             AND ROW(kept.entity_kind,kept.entity_key,kept.field)=ROW(NEW.entity_kind,NEW.entity_key,NEW.field)
                           ORDER BY kept_response.family_version DESC LIMIT 1) newest
                       JOIN public.stewardship_submission kept_census
                           ON kept_census.id=public.stewardship_response_census_anchor_v1(prior.id)
                       CROSS JOIN LATERAL (SELECT kept_census.answers #> CASE NEW.entity_kind
                             WHEN 'family' THEN ARRAY['family',NEW.field]
                             ELSE ARRAY['members',NEW.entity_key,NEW.field] END AS value) given
                       WHERE NEW.entity_kind IN ('family','member')
                         AND newest.execution NOT IN ('published','resolved_upstream','resolved_external','cancelled','superseded')
                         AND given.value IS NOT NULL
                         AND public.stewardship_response_comparison_v1(NEW.field,given.value)
                             IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(NEW.field,newest.submitted_value)))
              AND ROW(candidate.entity_kind,candidate.entity_key,candidate.field)=ROW(NEW.entity_kind,NEW.entity_key,NEW.field)
            ORDER BY earlier.family_version DESC LIMIT 1;
            -- A response drawn as the reviewed form (#1705) never carries a
            -- decision: a new row there is an item the Family changed again
            -- or a new one, To review against the baseline at this submit.
            carries_intent := FOUND AND NOT response.reviewed_view
                AND predecessor.execution NOT IN ('published','resolved_upstream','resolved_external','cancelled','superseded') AND (
                public.stewardship_response_comparison_v1(NEW.field,NEW.submitted_value)
                IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(NEW.field,predecessor.submitted_value));
            expected_baseline := source_field;
            IF carries_intent THEN
                expected_baseline := jsonb_build_object('available',predecessor.baseline_available,'value',predecessor.baseline_value);
                -- An approval resting on an Administrator's accepted
                -- ParishSoft value (#528, ADM-09.03) is not carried, as the
                -- accepted value itself is not: the new row is compared with
                -- the Family's baseline again and goes back to To review.
                active_base := EXISTS (SELECT 1 FROM public.stewardship_proposal_review base
                    WHERE base.proposal_id=predecessor.id AND base.accepted_base
                      AND base.accepted_source_id=predecessor.current_source_id
                      AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposal_review later
                          WHERE later.proposal_id=base.proposal_id
                            AND later.expected_version>base.expected_version
                            AND later.expected_version<predecessor.version
                            AND later.decision<>'approved'));
                IF ROW(NEW.decision,NEW.admin_value_set,NEW.admin_value)
                    IS DISTINCT FROM ROW(CASE WHEN active_base AND predecessor.decision='approved'
                        THEN 'unreviewed' ELSE predecessor.decision END,
                        predecessor.admin_value_set,predecessor.admin_value) THEN
                    RAISE EXCEPTION 'Proposal review state requires the same prior intent' USING ERRCODE='23514';
                END IF;
            ELSIF NEW.decision <> 'unreviewed' OR NEW.admin_value_set OR NEW.admin_value IS NOT NULL THEN
                RAISE EXCEPTION 'New proposal review state must be unreviewed' USING ERRCODE='23514';
            END IF;
            IF expected_baseline IS DISTINCT FROM jsonb_build_object('available',NEW.baseline_available,'value',NEW.baseline_value) THEN
                RAISE EXCEPTION 'Proposal baseline requires exact source or prior intent' USING ERRCODE='23514';
            END IF;
            submitted_key := public.stewardship_response_comparison_v1(NEW.field,NEW.submitted_value);
            baseline_key := public.stewardship_response_comparison_v1(NEW.field,NEW.baseline_value);
            current_key := public.stewardship_response_comparison_v1(NEW.field,NEW.current_value);
            IF ((NEW.current_available AND submitted_key IS NOT DISTINCT FROM current_key)
                OR (NOT NEW.current_available AND submitted_key IS NULL)
                OR (NEW.baseline_available AND submitted_key IS NOT DISTINCT FROM baseline_key))
               -- Except a change the parish added (#2008) that a response
               -- drawn as the reviewed form edited back to ParishSoft's
               -- value: its 'parish' entry names this Family's addition for
               -- this field, not withdrawn, with another value. The Family
               -- turned the added value down, which goes to review (the
               -- Administrator's decision 2); responses/proposals.py makes
               -- the same row.
               AND NOT (response.reviewed_view AND EXISTS (
                   SELECT 1 FROM jsonb_array_elements(response.shown_items) shown
                   JOIN public.stewardship_census_addition addition ON addition.id::text=shown->>'item'
                   WHERE shown->>'stream'='census' AND shown->>'shown'='parish'
                     AND ROW(shown->>'entity',shown->>'key',shown->>'field')
                         =ROW(NEW.entity_kind,NEW.entity_key,NEW.field)
                     AND ROW(addition.entity_kind,addition.entity_key,addition.field)
                         =ROW(NEW.entity_kind,NEW.entity_key,NEW.field)
                     AND addition.family_id=response.family_id
                     AND NOT EXISTS (SELECT 1 FROM public.stewardship_census_addition_resolution step
                         WHERE step.addition_id=addition.id AND step.action='withdrawn')
                     AND public.stewardship_response_comparison_v1(NEW.field,addition.value)
                         IS DISTINCT FROM submitted_key))
            THEN
                RAISE EXCEPTION 'Unchanged values cannot create actionable proposals' USING ERRCODE='23514';
            END IF;
            expected_execution := CASE
                WHEN NEW.current_available AND (NOT NEW.baseline_available OR current_key IS DISTINCT FROM baseline_key)
                THEN 'conflict' ELSE 'pending' END;
            IF NEW.execution <> expected_execution THEN
                RAISE EXCEPTION 'Proposal execution differs from its derived merge state' USING ERRCODE='23514';
            END IF;
        ELSE
            -- A final change never changes, except a change Entered by hand
            -- that the web login marks again over Entered incorrectly
            -- (#1737); a change Entered by hand, Updated in ParishSoft or
            -- Already in ParishSoft whose terminal step the web login undoes
            -- with Back to review (#1840): the web branch below admits each
            -- only with its paired resolution row, whose own guard checks the
            -- actor, the state and the note; and an Updated in ParishSoft
            -- change a refresh finds ParishSoft no longer holds (#1749),
            -- which moves to conflict only with its paired refresh check
            -- (below), never through the web login.
            IF (OLD.execution IN ('published','resolved_upstream','resolved_external','cancelled','superseded')
                    AND NOT (OLD.execution='resolved_external' AND current_user='pk_stewardship_web')
                    AND NOT (OLD.execution IN ('published','resolved_upstream')
                        AND current_user='pk_stewardship_web')
                    AND NOT (OLD.execution='published' AND NEW.execution='conflict'
                        AND current_user<>'pk_stewardship_web'))
                OR (to_jsonb(NEW)-ARRAY['current_available','current_value','current_source_id','admin_value_set','admin_value','decision','execution','superseded_by_id','version','updated_at'])
                    IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['current_available','current_value','current_source_id','admin_value_set','admin_value','decision','execution','superseded_by_id','version','updated_at'])
            THEN
                RAISE EXCEPTION 'Proposal history and terminal outcomes are immutable' USING ERRCODE='23514';
            END IF;
            -- An Updated in ParishSoft change becomes a Conflict (#1749) only
            -- with the refresh check the promotion recorded for it at its
            -- version, whose own guard checked ParishSoft's value against
            -- the snapshot and the change: the change takes that value and
            -- snapshot. The worker's reconciliation branch below then
            -- requires the fenced, pinned source and returns the decision
            -- to review. The web login's undo (#1840) is checked by its own
            -- branch below instead.
            IF OLD.execution='published' AND current_user<>'pk_stewardship_web' AND NOT EXISTS (
                SELECT 1 FROM public.stewardship_refresh_check k
                WHERE k.proposal_id=OLD.id AND k.item_version=OLD.version
                  AND k.outcome='conflict' AND k.snapshot_id=NEW.current_source_id
                  AND NEW.current_available
                  AND k.observed=jsonb_build_object('available',true,'value',NEW.current_value))
            THEN
                RAISE EXCEPTION 'An updated change becomes a Conflict only with its refresh check' USING ERRCODE='23514';
            END IF;
            IF current_user='pk_stewardship_worker'
               AND NEW.current_source_id IS NOT DISTINCT FROM OLD.current_source_id THEN
                -- ParishSoft publication (#528, BG-09): with the source
                -- reference unchanged (reconciliation always changes it),
                -- the worker changes only the execution, and only as the
                -- confirmed plan and its outcomes say. It queues an approved
                -- automatic Member change at the version its plan recorded,
                -- in a confirmed Production plan whose entity is unfinished,
                -- while the system is in Production mode and the live
                -- publication lease's task is running; it then publishes it
                -- when the entity's latest outcome is published, or returns
                -- it to pending or failed when that outcome is invalidated.
                -- The publication check also marks it Updated in ParishSoft
                -- (published, nothing written; #1890) when its plan, recorded
                -- in this transaction, found the value already in
                -- ParishSoft. It queues a change only while the
                -- current data lists its Member as an active, living Member
                -- of the change's Family (#1738, #1749), as preflight and the
                -- worker check before they read or write.
                IF ROW(NEW.current_available,NEW.current_value,NEW.admin_value_set,
                       NEW.admin_value,NEW.decision,NEW.superseded_by_id)
                   IS DISTINCT FROM
                   ROW(OLD.current_available,OLD.current_value,OLD.admin_value_set,
                       OLD.admin_value,OLD.decision,OLD.superseded_by_id)
                   OR NOT (
                   (OLD.execution IN ('pending','failed') AND NEW.execution='queued'
                       AND OLD.decision='approved' AND OLD.handling='api' AND OLD.entity_kind='member'
                       AND public.stewardship_member_source_status_v1(
                           (SELECT current_source.snapshot_id
                               FROM public.stewardship_source_current current_source
                               WHERE current_source.singleton),
                           OLD.entity_key,
                           (SELECT listed_family.family_duid
                               FROM public.stewardship_submission listed_response
                               JOIN public.stewardship_family_campaign listed_family
                                   ON listed_family.id=listed_response.family_id
                               WHERE listed_response.id=OLD.submission_id))='current'
                       AND EXISTS (SELECT 1 FROM public.stewardship_publication_field f
                           JOIN public.stewardship_publication_entity e ON e.id=f.entity_id
                           JOIN public.stewardship_publication_plan p ON p.id=e.plan_id
                           JOIN public.stewardship_publication_confirmation c ON c.plan_id=p.id
                           WHERE f.proposal_id=OLD.id AND f.proposal_version=OLD.version AND f.outcome='write'
                             AND e.planned_sha256 IS NOT NULL AND NOT p.testing
                             AND NOT EXISTS (SELECT 1 FROM public.stewardship_publication_outcome o
                                 WHERE o.entity_id=e.id AND o.result IN ('published','invalidated')))
                       AND EXISTS (SELECT 1 FROM public.stewardship_system_configuration
                           WHERE mode='production')
                       AND EXISTS (SELECT 1 FROM public.stewardship_source_lease l
                           JOIN public.stewardship_task_run t ON t.id=l.owner_id
                           WHERE l.singleton AND l.phase='publication'
                             AND l.expires_at>clock_timestamp() AND t.state='running'
                             AND t.fence=l.task_fence AND t.worker_id=l.worker_id
                             AND t.lease_expires_at>clock_timestamp()))
                   OR (OLD.execution='queued' AND NEW.execution IN ('published','pending','failed')
                       -- Only the plan that queued it settles it: the latest
                       -- confirmed plan writing it at that version, since an
                       -- earlier one (invalidated without queueing) had to
                       -- finish before a later one could be confirmed.
                       AND (SELECT latest.result FROM public.stewardship_publication_field f
                           JOIN public.stewardship_publication_entity e ON e.id=f.entity_id
                           JOIN public.stewardship_publication_confirmation c ON c.plan_id=e.plan_id
                           LEFT JOIN LATERAL (SELECT o.result FROM public.stewardship_publication_outcome o
                               WHERE o.entity_id=f.entity_id ORDER BY o.attempt DESC LIMIT 1) latest ON true
                           WHERE f.proposal_id=OLD.id AND f.proposal_version=OLD.version-1
                             AND f.outcome='write'
                           ORDER BY c.created_at DESC, c.id DESC LIMIT 1)
                       IS NOT DISTINCT FROM CASE WHEN NEW.execution='published'
                           THEN 'published' ELSE 'invalidated' END)
                   -- The publication check (#528, ADM-09): a Production-mode
                   -- plan recorded in this same transaction found the value
                   -- already in ParishSoft, so the change is Updated in
                   -- ParishSoft (published) at the next version and nothing
                   -- is written; the refresh then confirms it after that step,
                   -- as every update (#1890, strict phase order; it was
                   -- resolved upstream, Confirmed at once, before). The plan
                   -- guard stamps created_at with transaction_timestamp(), so a
                   -- plan committed earlier never matches; published is
                   -- terminal: only the web login's Back to review (#1840,
                   -- with its resolution row) undoes the mark.
                   OR (OLD.execution IN ('pending','failed') AND NEW.execution='published'
                       AND OLD.decision='approved' AND OLD.handling='api' AND OLD.entity_kind='member'
                       AND EXISTS (SELECT 1 FROM public.stewardship_publication_field f
                           JOIN public.stewardship_publication_entity e ON e.id=f.entity_id
                           JOIN public.stewardship_publication_plan p ON p.id=e.plan_id
                           WHERE f.proposal_id=OLD.id AND f.proposal_version=OLD.version
                             AND f.outcome='already_in_parishsoft'
                             AND NOT p.testing AND p.created_at=transaction_timestamp())))
                THEN
                    RAISE EXCEPTION 'Proposal publication requires its confirmed plan and outcome' USING ERRCODE='23514';
                END IF;
            ELSIF current_user='pk_stewardship_worker' THEN
                -- Strict phase order (#1890): a refresh confirms a change only
                -- after its step, so reconciliation resolves upstream only a
                -- change an update run has queued; an open change ParishSoft
                -- already holds keeps its stage (To review, Ready, To enter by
                -- hand) with ParishSoft's value stored on it.
                IF NEW.execution NOT IN ('pending','conflict','resolved_upstream','cancelled')
                   OR (NEW.execution='resolved_upstream' AND OLD.execution<>'queued')
                   OR NEW.current_source_id=OLD.current_source_id
                   OR NOT public.stewardship_response_source_owner_v1(NEW.current_source_id)
                   OR NOT EXISTS (SELECT 1 FROM public.stewardship_source_pin
                       WHERE snapshot_id=NEW.current_source_id AND parent_kind='submission'
                         AND parent_id=NEW.submission_id AND expires_at IS NULL)
                THEN
                    RAISE EXCEPTION 'Proposal reconciliation requires fenced protected source' USING ERRCODE='23514';
                END IF;
                -- Reconciliation changes the source reference only when
                -- ParishSoft's value changed, so an Administrator's accepted
                -- value at the old reference (#528, ADM-09.03) is stale now.
                -- An approval resting on it goes back to To review while the
                -- change stays open. A queued change keeps its approval (the
                -- publish worker owns it then); its plan, merged against the
                -- Family's baseline again, can only meet a conflict. (The
                -- CASE is in parentheses: an IF condition ends at its first
                -- THEN outside them.)
                -- An Updated in ParishSoft change a refresh found
                -- ParishSoft no longer holds (#1749) goes back to To
                -- review too: its approval is decided again, never carried
                -- by a later refresh or the Family's same answer back
                -- into force over the undo in ParishSoft. Nothing else
                -- here changes the decision.
                -- Strict phase order (#1890) leaves a change ParishSoft
                -- caught up with open (pending) instead of resolving it
                -- upstream, and then nothing is left to write, so the stale
                -- base protects nothing: an approval kept over a Conflict
                -- keeps its stage (Ready, To enter by hand). The worker's
                -- merge says when ParishSoft holds the carried value, as it
                -- chose resolved_upstream before; this guard, which cannot
                -- compare field values canonically, admits the kept
                -- approval only on a pending outcome whose ParishSoft value
                -- moved off the baseline, which every caught-up value does
                -- unless the reviewer's Edit is the baseline value itself.
                IF NEW.decision IS DISTINCT FROM (CASE WHEN OLD.execution='published'
                       THEN 'unreviewed' WHEN OLD.decision='approved'
                       AND OLD.execution IN ('pending','failed')
                       AND NEW.execution IN ('pending','conflict')
                       AND EXISTS (SELECT 1 FROM public.stewardship_proposal_review base
                    WHERE base.proposal_id=OLD.id AND base.accepted_base
                      AND base.accepted_source_id=OLD.current_source_id
                      AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposal_review later
                          WHERE later.proposal_id=base.proposal_id
                            AND later.expected_version>base.expected_version
                            AND later.expected_version<OLD.version
                            AND later.decision<>'approved'))
                       THEN 'unreviewed' ELSE OLD.decision END)
                   AND NOT (OLD.execution<>'published' AND NEW.decision=OLD.decision
                       AND NEW.execution='pending' AND NEW.current_available
                       AND (OLD.admin_value_set
                           OR NEW.current_value IS DISTINCT FROM OLD.baseline_value))
                THEN
                    RAISE EXCEPTION 'Proposal reconciliation must return a stale accepted approval to review' USING ERRCODE='23514';
                END IF;
            ELSIF current_user='pk_stewardship_web' THEN
                -- A Staff or Administrator resolution (#528) is admitted only
                -- with its paired history row, whose own guard checked the
                -- actor, the campaign and the starting state: it changes the
                -- execution (entered) or the decision (ignored, reopened),
                -- nothing else, and advances the version by one. Any other
                -- web change must be a replacement by a later Family response,
                -- which never changes the decision and never resolves a change
                -- upstream (strict phase order, #1895: an unchanged answer
                -- keeps a change ParishSoft already holds, and an answer set
                -- back withdraws one). A change Entered by hand
                -- takes only a resolution (#1737): Entered by hand again keeps
                -- it entered. Back to review (reopened) of a terminal step
                -- (#1840: Entered by hand, Updated in ParishSoft, Already in
                -- ParishSoft) makes it pending, open to reconciliation again,
                -- with the decision behind the step kept: approved, also for
                -- a change that Entered by hand accepted in one step (decision
                -- 2, unreviewed until now), and unreviewed for a change
                -- ParishSoft already held that nobody approved (To review).
                -- Reopening an Ignore keeps the execution (AND binds before
                -- OR).
                IF NOT EXISTS (
                    SELECT 1 FROM public.stewardship_proposal_resolution r
                    WHERE r.proposal_id=OLD.id AND r.expected_version=OLD.version
                      AND NEW.version=OLD.version+1
                      AND ROW(NEW.current_available,NEW.current_value,NEW.current_source_id,
                              NEW.admin_value_set,NEW.admin_value,NEW.superseded_by_id)
                          IS NOT DISTINCT FROM
                          ROW(OLD.current_available,OLD.current_value,OLD.current_source_id,
                              OLD.admin_value_set,OLD.admin_value,OLD.superseded_by_id)
                      AND CASE r.action
                          WHEN 'entered' THEN NEW.execution='resolved_external'
                              AND NEW.decision=OLD.decision
                          WHEN 'ignored' THEN NEW.decision='ignored'
                              AND NEW.execution=OLD.execution
                              AND OLD.execution NOT IN ('resolved_external','published','resolved_upstream')
                          WHEN 'reopened' THEN NEW.decision='unreviewed'
                              AND NEW.execution=OLD.execution
                              AND OLD.execution NOT IN ('resolved_external','published','resolved_upstream')
                              OR (OLD.execution IN ('resolved_external','published','resolved_upstream')
                                  AND NEW.execution='pending'
                                  AND NEW.decision=(CASE WHEN OLD.execution='resolved_upstream'
                                      AND OLD.decision<>'approved' THEN 'unreviewed' ELSE 'approved' END))
                          ELSE false END)
                   -- An Administrator's review of an Automatic change (#528,
                   -- ADM-09) is admitted the same way, only with its paired
                   -- review row, whose own guard checked the actor, the
                   -- campaign and the starting state: the decision and the
                   -- edit fields become exactly what the row records, nothing
                   -- else changes, and the version advances by one. A review
                   -- that resolves a conflict (ADM-09.03, the row accepts
                   -- ParishSoft's current value) also moves it from conflict to
                   -- pending; a decision review that takes a resolved change
                   -- (an active accepted base) away from approved undoes that,
                   -- putting it back to conflict; every other review keeps the
                   -- execution.
                   -- An entered change takes neither a review nor a Family's
                   -- replacement (#1737), nor does an updated or already
                   -- held one the web login may now undo (#1840).
                   AND (OLD.execution IN ('resolved_external','published','resolved_upstream') OR (NOT EXISTS (
                    SELECT 1 FROM public.stewardship_proposal_review v
                    WHERE v.proposal_id=OLD.id AND v.expected_version=OLD.version
                      AND NEW.version=OLD.version+1
                      AND ROW(NEW.decision,NEW.admin_value_set,NEW.admin_value)
                          IS NOT DISTINCT FROM ROW(v.decision,v.admin_value_set,v.admin_value)
                      AND ROW(NEW.current_available,NEW.current_value,NEW.current_source_id,
                              NEW.superseded_by_id)
                          IS NOT DISTINCT FROM
                          ROW(OLD.current_available,OLD.current_value,OLD.current_source_id,
                              OLD.superseded_by_id)
                      AND CASE WHEN v.accepted_base
                          THEN OLD.execution='conflict' AND NEW.execution='pending'
                          WHEN v.decision<>'approved' AND EXISTS (SELECT 1 FROM public.stewardship_proposal_review base
                    WHERE base.proposal_id=OLD.id AND base.accepted_base
                      AND base.accepted_source_id=OLD.current_source_id
                      AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposal_review later
                          WHERE later.proposal_id=base.proposal_id
                            AND later.expected_version>base.expected_version
                            AND later.expected_version<OLD.version
                            AND later.decision<>'approved'))
                          THEN NEW.execution='conflict'
                          ELSE NEW.execution=OLD.execution END)
                   AND (NEW.decision<>OLD.decision
                   OR NEW.execution NOT IN ('superseded','cancelled')
                   OR NOT EXISTS (
                       SELECT 1 FROM public.stewardship_submission later
                       JOIN public.stewardship_family_form_baseline baseline ON baseline.id=later.baseline_id
                       JOIN public.stewardship_submission earlier ON earlier.id=OLD.submission_id
                       WHERE baseline.state='open'
                         AND later.family_id=earlier.family_id AND later.campaign_id=earlier.campaign_id
                         AND later.mode=earlier.mode
                         AND later.rehearsal_epoch_id IS NOT DISTINCT FROM earlier.rehearsal_epoch_id
                         AND later.family_version>earlier.family_version
                         AND (((public.stewardship_response_census_anchor_v1(later.prior_submission_id)=earlier.id OR (OLD.entity_kind='member'
                              AND OLD.field IN ('moved_household','deceased_status','death_date')))
                         AND OLD.id=(
                             SELECT candidate.id FROM public.stewardship_proposed_change candidate
                             JOIN public.stewardship_submission history ON history.id=candidate.submission_id
                             JOIN public.stewardship_submission prior ON prior.id=later.prior_submission_id
                             WHERE history.family_id=later.family_id AND history.campaign_id=later.campaign_id
                               AND history.mode=later.mode
                               AND history.rehearsal_epoch_id IS NOT DISTINCT FROM later.rehearsal_epoch_id
                               AND history.family_version<=prior.family_version
                               AND (history.id=public.stewardship_response_census_anchor_v1(prior.id) OR (OLD.entity_kind='member'
                                    AND OLD.field IN ('moved_household','deceased_status','death_date')))
                               AND ROW(candidate.entity_kind,candidate.entity_key,candidate.field)=
                                   ROW(OLD.entity_kind,OLD.entity_key,OLD.field)
                             ORDER BY history.family_version DESC LIMIT 1))
                           -- An open change ParishSoft already holds, which
                           -- the Family answered again unchanged, stays on its
                           -- earlier response (#1895): the predecessor lookup
                           -- above finds it the same way.
                           OR OLD.id=(SELECT newest.id FROM (
                                   SELECT kept.id, kept.execution, kept.submitted_value
                                   FROM public.stewardship_proposed_change kept
                                   JOIN public.stewardship_submission kept_response ON kept_response.id=kept.submission_id
                                   JOIN public.stewardship_submission kept_prior ON kept_prior.id=later.prior_submission_id
                                   WHERE kept_response.family_id=kept_prior.family_id
                                     AND kept_response.campaign_id=kept_prior.campaign_id
                                     AND kept_response.mode=kept_prior.mode
                                     AND kept_response.rehearsal_epoch_id IS NOT DISTINCT FROM kept_prior.rehearsal_epoch_id
                                     AND kept_response.family_version<=kept_prior.family_version
                                     AND ROW(kept.entity_kind,kept.entity_key,kept.field)=ROW(OLD.entity_kind,OLD.entity_key,OLD.field)
                                   ORDER BY kept_response.family_version DESC LIMIT 1) newest
                               JOIN public.stewardship_submission kept_census
                                   ON kept_census.id=public.stewardship_response_census_anchor_v1(later.prior_submission_id)
                               CROSS JOIN LATERAL (SELECT kept_census.answers #> CASE OLD.entity_kind
                                     WHEN 'family' THEN ARRAY['family',OLD.field]
                                     ELSE ARRAY['members',OLD.entity_key,OLD.field] END AS value) given
                               WHERE OLD.entity_kind IN ('family','member')
                                 AND newest.execution NOT IN ('published','resolved_upstream','resolved_external','cancelled','superseded')
                                 AND given.value IS NOT NULL
                                 AND public.stewardship_response_comparison_v1(OLD.field,given.value)
                                     IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(OLD.field,newest.submitted_value))
                           -- A change the prior census response, drawn as the reviewed
                           -- form (#1705), showed and left as shown, the Family's answer or
                           -- a reviewer's Edit (#1909): it stays on its earlier response,
                           -- and effective.proposal_index finds it for the next response
                           -- (_shown_still_answered), so a response not drawn as the
                           -- reviewed form carries it or replaces it.
                           OR EXISTS (SELECT 1 FROM public.stewardship_submission shown_census
                               CROSS JOIN LATERAL jsonb_array_elements(shown_census.shown_items) shown
                               CROSS JOIN LATERAL (SELECT shown_census.answers #> CASE OLD.entity_kind
                                     WHEN 'family' THEN ARRAY['family',OLD.field]
                                     WHEN 'member' THEN ARRAY['members',OLD.entity_key,OLD.field]
                                     ELSE ARRAY['proposed_members',OLD.entity_key] END AS value) given
                               WHERE shown_census.id=public.stewardship_response_census_anchor_v1(later.prior_submission_id)
                                 AND shown_census.reviewed_view
                                 AND shown->>'stream'='census' AND shown->>'item'=OLD.id::text
                                 AND OLD.execution NOT IN ('cancelled','superseded')
                                 AND CASE shown->>'shown'
                                     WHEN 'baseline' THEN true
                                     WHEN 'family' THEN given.value IS NOT NULL
                                         AND public.stewardship_response_comparison_v1(OLD.field,given.value)
                                             IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(OLD.field,OLD.submitted_value)
                                     WHEN 'reviewer' THEN given.value IS NOT NULL AND EXISTS (
                                         SELECT 1 FROM public.stewardship_proposal_review edit
                                         JOIN public.stewardship_proposed_change edited ON edited.id=edit.proposal_id
                                         JOIN public.stewardship_submission edited_response
                                             ON edited_response.id=edited.submission_id
                                         WHERE edit.id::text=shown->>'decision' AND edit.admin_value_set
                                           AND ROW(edited.entity_kind,edited.entity_key,edited.field)
                                               =ROW(OLD.entity_kind,OLD.entity_key,OLD.field)
                                           AND edited_response.family_id=shown_census.family_id
                                           AND public.stewardship_response_comparison_v1(OLD.field,edit.admin_value)
                                               IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(OLD.field,given.value))
                                     ELSE false END)
                           -- A reviewed form (#1705) names each change it
                           -- showed, which a Family that left it as shown kept
                           -- on its earlier response: such a change, on any
                           -- earlier response, is the one the new answer
                           -- replaces or withdraws.
                           OR (later.reviewed_view AND EXISTS (
                               SELECT 1 FROM jsonb_array_elements(later.shown_items) shown
                               WHERE shown->>'stream'='census' AND shown->>'item'=OLD.id::text)))
                         AND (NEW.execution <> 'superseded' OR EXISTS (
                             SELECT 1 FROM public.stewardship_proposed_change successor
                             WHERE successor.id=NEW.superseded_by_id AND successor.submission_id=later.id))
                   ))))
                THEN
                    RAISE EXCEPTION 'Proposal replacement requires a new final Family response' USING ERRCODE='23514';
                END IF;
            END IF;
        END IF;
    ELSIF TG_TABLE_NAME='stewardship_additional_information' THEN
        IF NEW.text IS DISTINCT FROM response.answers->>'additional_information'
            OR length(NEW.text)>5000 OR btrim(NEW.text)='' THEN
            RAISE EXCEPTION 'Follow-up requires the submitted text' USING ERRCODE='23514';
        END IF;
        IF TG_OP='UPDATE' AND (
            (to_jsonb(NEW)-ARRAY['disposition','replacement_id','follow_up_needed','followed_up_at','version','updated_at'])
                IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['disposition','replacement_id','follow_up_needed','followed_up_at','version','updated_at'])
            OR (OLD.disposition <> 'current_actionable' AND ROW(NEW.disposition,NEW.replacement_id) IS DISTINCT FROM ROW(OLD.disposition,OLD.replacement_id))
        ) THEN
            RAISE EXCEPTION 'Follow-up text and disposition history are immutable' USING ERRCODE='23514';
        END IF;
    END IF;
    IF TG_OP='UPDATE' THEN
        IF NEW.version <> OLD.version+1 THEN
            RAISE EXCEPTION 'Response detail must advance its version' USING ERRCODE='23514';
        END IF;
        NEW.updated_at := clock_timestamp();
    END IF;
    RETURN NEW;
END;
$$;

-- What replaces a census change or a request: one of the same answers, and one
-- current request per Family among them. Newest definition: guards.sql.
CREATE OR REPLACE FUNCTION public.stewardship_response_successor_v1() RETURNS trigger
    LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE actual record;
BEGIN
    IF TG_TABLE_NAME='stewardship_proposed_change' THEN
        IF EXISTS (SELECT 1 FROM public.stewardship_proposed_change proposal
            WHERE proposal.id=NEW.id AND NOT EXISTS (
                SELECT 1 FROM public.stewardship_source_pin
                WHERE snapshot_id=proposal.current_source_id AND parent_kind='submission'
                  AND parent_id=proposal.submission_id AND expires_at IS NULL))
        THEN
            RAISE EXCEPTION 'Proposal comparison requires retained source protection' USING ERRCODE='23514';
        END IF;
        SELECT execution,superseded_by_id INTO actual FROM public.stewardship_proposed_change WHERE id=NEW.id;
        IF NOT FOUND THEN RETURN NULL; END IF;
        IF (actual.execution='superseded') IS DISTINCT FROM (actual.superseded_by_id IS NOT NULL) THEN
            RAISE EXCEPTION 'Proposal supersession requires an exact successor' USING ERRCODE='23514';
        END IF;
        IF actual.superseded_by_id IS NOT NULL THEN
            IF NOT EXISTS (
                SELECT 1 FROM public.stewardship_proposed_change successor
                JOIN public.stewardship_submission later ON later.id=successor.submission_id
                JOIN public.stewardship_submission earlier ON earlier.id=NEW.submission_id
                WHERE successor.id=actual.superseded_by_id
                  AND ROW(successor.entity_kind,successor.entity_key,successor.field)=ROW(NEW.entity_kind,NEW.entity_key,NEW.field)
                  AND later.family_id=earlier.family_id AND later.mode=earlier.mode
                  AND later.rehearsal_epoch_id IS NOT DISTINCT FROM earlier.rehearsal_epoch_id
                  AND later.family_version>earlier.family_version
            ) THEN
                RAISE EXCEPTION 'Proposal successor has incompatible provenance' USING ERRCODE='23514';
            END IF;
        END IF;
    ELSE
        SELECT disposition,replacement_id INTO actual FROM public.stewardship_additional_information WHERE id=NEW.id;
        IF NOT FOUND THEN RETURN NULL; END IF;
        IF actual.replacement_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM public.stewardship_additional_information successor
            JOIN public.stewardship_submission later ON later.id=successor.submission_id
            JOIN public.stewardship_submission earlier ON earlier.id=NEW.submission_id
            WHERE successor.id=actual.replacement_id AND later.family_id=earlier.family_id
              AND later.mode=earlier.mode
              AND later.rehearsal_epoch_id IS NOT DISTINCT FROM earlier.rehearsal_epoch_id
              AND later.family_version>earlier.family_version
        ) THEN
            RAISE EXCEPTION 'Follow-up replacement has incompatible provenance' USING ERRCODE='23514';
        END IF;
        IF actual.disposition='current_actionable' AND (
            SELECT count(*) FROM public.stewardship_additional_information item
            JOIN public.stewardship_submission response ON response.id=item.submission_id
            JOIN public.stewardship_submission own ON own.id=NEW.submission_id
            WHERE item.disposition='current_actionable' AND response.family_id=own.family_id
              AND response.mode=own.mode
              AND response.rehearsal_epoch_id IS NOT DISTINCT FROM own.rehearsal_epoch_id
        ) <> 1 THEN
            RAISE EXCEPTION 'Family has multiple actionable follow-up items' USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NULL;
END;
$$;

-- What every response must leave behind, checked when its transaction ends.
-- Newest definition: 0170_parish_added_shown.sql.
CREATE OR REPLACE FUNCTION public.stewardship_submission_effects_v1() RETURNS trigger
    LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    answer record; source_field jsonb; submitted_key text;
    prior public.stewardship_proposed_change;
    latest_text text; prior_text text; replacement_id uuid;
    prior_followup public.stewardship_additional_information;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.stewardship_submission WHERE id=NEW.id) THEN RETURN NULL; END IF;
    IF NOT EXISTS (SELECT 1 FROM public.stewardship_family_form_baseline
                  WHERE id=NEW.baseline_id AND state='submitted')
       OR NOT EXISTS (SELECT 1 FROM public.stewardship_submission_receipt WHERE submission_id=NEW.id)
       OR EXISTS (
           SELECT source_id FROM (VALUES (NEW.reviewed_source_id),(NEW.validation_source_id)) inputs(source_id)
           WHERE NOT EXISTS (SELECT 1 FROM public.stewardship_source_pin
               WHERE parent_kind='submission' AND parent_id=NEW.id AND snapshot_id=inputs.source_id AND expires_at IS NULL)
       ) THEN
        RAISE EXCEPTION 'Submission requires atomic baseline, receipt and source protection' USING ERRCODE='23514';
    END IF;
    -- What the form showed (#1705) is its baseline's, copied unchanged: the
    -- reviewed rules below and the derived and Ministry guards trust it.
    IF ROW(NEW.reviewed_view,NEW.shown_items) IS DISTINCT FROM (
        SELECT ROW(baseline.reviewed_view,baseline.shown_items)
        FROM public.stewardship_family_form_baseline baseline WHERE baseline.id=NEW.baseline_id) THEN
        RAISE EXCEPTION 'Submission must keep what its form showed' USING ERRCODE='23514';
    END IF;
    IF NEW.mode='live' AND (
        NOT EXISTS (SELECT 1 FROM public.stewardship_family_campaign family
            WHERE family.id=NEW.family_id
              AND family.first_live_submission_id=(SELECT id FROM public.stewardship_submission
                WHERE family_id=NEW.family_id AND mode='live' ORDER BY family_version LIMIT 1)
              AND family.effective_submission_id=(SELECT id FROM public.stewardship_submission
                WHERE family_id=NEW.family_id AND mode='live' ORDER BY family_version DESC LIMIT 1))
        OR NOT EXISTS (SELECT 1 FROM public.stewardship_campaign
                       WHERE id=NEW.campaign_id AND first_live_submission_at IS NOT NULL)
        OR EXISTS (SELECT scope FROM (VALUES ('historical'),('current')) populations(scope)
            WHERE NOT EXISTS (SELECT 1 FROM public.stewardship_fact_demand
                WHERE campaign_id=NEW.campaign_id AND population_scope=populations.scope
                  AND requested_submission_watermark >= NEW.campaign_sequence))
    ) THEN
        RAISE EXCEPTION 'Live response requires atomic selectors and fact demand' USING ERRCODE='23514';
    END IF;
    -- Child guards validate rows that exist. This parent guard also detects a
    -- missing derivation owner, including replacement/withdrawal with no new row.
    IF NEW.answers->'family' OPERATOR(pg_catalog.?) 'home_address' THEN
        FOR answer IN
            SELECT 'family' AS entity, family.family_duid::text AS identity,
                   field.key AS field, field.value AS value
            FROM public.stewardship_family_campaign family,
                 jsonb_each(NEW.answers->'family') field
            WHERE family.id=NEW.family_id
              AND field.key IN ('home_address','mailing_address','email_opt_out')
            UNION ALL
            SELECT 'member', member.key, field.key, field.value
            FROM jsonb_each(NEW.answers->'members') member,
                 jsonb_each(member.value) field
            WHERE field.key <> 'confirmed'
              AND NOT (field.key='death_date' AND field.value='null'::jsonb)
            UNION ALL
            SELECT 'proposed_member', member.key, 'new_member', member.value
            FROM jsonb_each(NEW.answers->'proposed_members') member
        LOOP
            source_field := CASE answer.entity
                WHEN 'family' THEN public.stewardship_response_household_source_v1(
                    NEW.validation_source_id,NEW.family_id,answer.identity,answer.field)
                WHEN 'member' THEN public.stewardship_response_field_source_v1(
                    NEW.validation_source_id,NEW.family_id,answer.identity,answer.field)
                ELSE jsonb_build_object('available',false,'value',NULL) END;
            submitted_key := public.stewardship_response_comparison_v1(answer.field,answer.value);
            IF NOT ((source_field->'available'='true'::jsonb AND submitted_key IS NOT DISTINCT FROM
                     public.stewardship_response_comparison_v1(answer.field,source_field->'value'))
                    OR (source_field->'available'='false'::jsonb AND answer.value='null'::jsonb))
               AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposed_change proposal
                   WHERE proposal.submission_id=NEW.id AND proposal.entity_kind=answer.entity
                     AND proposal.entity_key=answer.identity AND proposal.field=answer.field)
               -- The same answer again for a change already entered by hand
               -- or published, which the download may not show yet, keeps
               -- that change and makes no row (the review pipeline's
               -- resubmission rule, #1683): the newest earlier change for
               -- the key is entered or published with this very answer, and
               -- the prior census response gave it too. Without that, an
               -- answer set back to ParishSoft's value in between (which
               -- makes no row) would let the old answer again pass with no
               -- row, where responses/proposals.py makes a new one. Not for
               -- a terminal request, which is no longer presented once
               -- entered, so asking for it again is a new request.
               AND ((answer.entity='member'
                     AND answer.field IN ('moved_household','deceased_status','death_date'))
                    OR NOT EXISTS (SELECT 1 FROM (
                   SELECT proposal.execution, proposal.submitted_value
                   FROM public.stewardship_proposed_change proposal
                   JOIN public.stewardship_submission history ON history.id=proposal.submission_id
                   WHERE history.family_id=NEW.family_id AND history.campaign_id=NEW.campaign_id
                     AND history.mode=NEW.mode
                     AND history.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
                     AND history.family_version<NEW.family_version
                     AND proposal.entity_kind=answer.entity
                     AND proposal.entity_key=answer.identity AND proposal.field=answer.field
                   ORDER BY history.family_version DESC LIMIT 1) latest
                   JOIN public.stewardship_submission census_prior
                     ON census_prior.id=public.stewardship_response_census_anchor_v1(NEW.prior_submission_id)
                   CROSS JOIN LATERAL (SELECT census_prior.answers #> CASE answer.entity
                         WHEN 'family' THEN ARRAY['family',answer.field]
                         WHEN 'member' THEN ARRAY['members',answer.identity,answer.field]
                         ELSE ARRAY['proposed_members',answer.identity] END AS value) given
                   WHERE latest.execution IN ('published','resolved_external')
                     AND public.stewardship_response_comparison_v1(answer.field,latest.submitted_value)
                         IS NOT DISTINCT FROM submitted_key
                     AND given.value IS NOT NULL
                     AND public.stewardship_response_comparison_v1(answer.field,given.value)
                         IS NOT DISTINCT FROM submitted_key))
               -- A response drawn as the reviewed form (#1705) left this
               -- answer as the form showed it (the Family's answer or the
               -- reviewer's value of a change in force on an earlier
               -- response of this Family): that change stays as it is and
               -- no row is made (reviewed rule 1; responses/proposals.py
               -- derives the same).
               AND NOT (NEW.reviewed_view AND EXISTS (
                   SELECT 1 FROM jsonb_array_elements(NEW.shown_items) shown
                   JOIN public.stewardship_proposed_change item ON item.id::text=shown->>'item'
                   JOIN public.stewardship_submission history ON history.id=item.submission_id
                   WHERE shown->>'stream'='census'
                     AND ROW(shown->>'entity',shown->>'key',shown->>'field')
                         =ROW(answer.entity,answer.identity,answer.field)
                     AND ROW(item.entity_kind,item.entity_key,item.field)
                         =ROW(answer.entity,answer.identity,answer.field)
                     AND history.family_id=NEW.family_id AND history.campaign_id=NEW.campaign_id
                     AND history.mode=NEW.mode
                     AND history.family_version<NEW.family_version
                     AND item.execution NOT IN ('cancelled','superseded')
                     AND ((shown->>'shown'='family'
                           AND public.stewardship_response_comparison_v1(answer.field,item.submitted_value)
                               IS NOT DISTINCT FROM submitted_key)
                          OR (shown->>'shown'='reviewer' AND EXISTS (
                              SELECT 1 FROM public.stewardship_proposal_review edit
                              JOIN public.stewardship_proposed_change edited ON edited.id=edit.proposal_id
                              JOIN public.stewardship_submission edited_response
                                  ON edited_response.id=edited.submission_id
                              WHERE edit.id::text=shown->>'decision' AND edit.admin_value_set
                                AND ROW(edited.entity_kind,edited.entity_key,edited.field)
                                    =ROW(item.entity_kind,item.entity_key,item.field)
                                AND edited_response.family_id=NEW.family_id
                                AND public.stewardship_response_comparison_v1(answer.field,edit.admin_value)
                                    IS NOT DISTINCT FROM submitted_key)))))
               -- A change the parish added (#2008) that a response drawn as
               -- the reviewed form left as shown, the added value in its
               -- field: no Family change is made (reviewed rule 1;
               -- responses/proposals.py derives the same). The entry names
               -- this Family's addition for this very field, not withdrawn
               -- (withdrawn is final), whose value is the answer.
               AND NOT (NEW.reviewed_view AND EXISTS (
                   SELECT 1 FROM jsonb_array_elements(NEW.shown_items) shown
                   JOIN public.stewardship_census_addition addition ON addition.id::text=shown->>'item'
                   WHERE shown->>'stream'='census' AND shown->>'shown'='parish'
                     AND ROW(shown->>'entity',shown->>'key',shown->>'field')
                         =ROW(answer.entity,answer.identity,answer.field)
                     AND ROW(addition.entity_kind,addition.entity_key,addition.field)
                         =ROW(answer.entity,answer.identity,answer.field)
                     AND addition.family_id=NEW.family_id
                     AND NOT EXISTS (SELECT 1 FROM public.stewardship_census_addition_resolution step
                         WHERE step.addition_id=addition.id AND step.action='withdrawn')
                     AND public.stewardship_response_comparison_v1(answer.field,addition.value)
                         IS NOT DISTINCT FROM submitted_key))
            THEN
                RAISE EXCEPTION 'Submitted census change requires atomic derived work' USING ERRCODE='23514';
            END IF;
            -- Under that same 'parish' entry any other answer is an
            -- ordinary Family change To review (#2008, the Administrator's
            -- decision 2), so it needs its row even where it is
            -- ParishSoft's value or an Ignored change's (the rules above
            -- would admit none); responses/proposals.py makes the same.
            IF NEW.reviewed_view
               AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposed_change proposal
                   WHERE proposal.submission_id=NEW.id AND proposal.entity_kind=answer.entity
                     AND proposal.entity_key=answer.identity AND proposal.field=answer.field)
               AND EXISTS (
                   SELECT 1 FROM jsonb_array_elements(NEW.shown_items) shown
                   JOIN public.stewardship_census_addition addition ON addition.id::text=shown->>'item'
                   WHERE shown->>'stream'='census' AND shown->>'shown'='parish'
                     AND ROW(shown->>'entity',shown->>'key',shown->>'field')
                         =ROW(answer.entity,answer.identity,answer.field)
                     AND ROW(addition.entity_kind,addition.entity_key,addition.field)
                         =ROW(answer.entity,answer.identity,answer.field)
                     AND addition.family_id=NEW.family_id
                     AND NOT EXISTS (SELECT 1 FROM public.stewardship_census_addition_resolution step
                         WHERE step.addition_id=addition.id AND step.action='withdrawn')
                     AND public.stewardship_response_comparison_v1(answer.field,addition.value)
                         IS DISTINCT FROM submitted_key)
            THEN
                RAISE EXCEPTION 'An edited census change the parish added requires a Family change' USING ERRCODE='23514';
            END IF;
        END LOOP;
        FOR prior IN
            SELECT DISTINCT ON (proposal.entity_kind,proposal.entity_key,proposal.field) proposal.*
            FROM public.stewardship_proposed_change proposal
            JOIN public.stewardship_submission history ON history.id=proposal.submission_id
            JOIN public.stewardship_submission previous ON previous.id=NEW.prior_submission_id
            WHERE history.family_id=NEW.family_id AND history.campaign_id=NEW.campaign_id
              AND history.mode=NEW.mode
              AND history.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
              AND history.family_version<=previous.family_version
              AND (history.id=public.stewardship_response_census_anchor_v1(previous.id)
                   OR (proposal.entity_kind='member'
                       AND proposal.field IN ('moved_household','deceased_status','death_date'))
                   -- An open change kept on an earlier response (#1895).
                   OR proposal.id=(SELECT newest.id FROM (
                           SELECT kept.id, kept.execution, kept.submitted_value
                           FROM public.stewardship_proposed_change kept
                           JOIN public.stewardship_submission kept_response ON kept_response.id=kept.submission_id
                           JOIN public.stewardship_submission kept_prior ON kept_prior.id=previous.id
                           WHERE kept_response.family_id=kept_prior.family_id
                             AND kept_response.campaign_id=kept_prior.campaign_id
                             AND kept_response.mode=kept_prior.mode
                             AND kept_response.rehearsal_epoch_id IS NOT DISTINCT FROM kept_prior.rehearsal_epoch_id
                             AND kept_response.family_version<=kept_prior.family_version
                             AND ROW(kept.entity_kind,kept.entity_key,kept.field)=ROW(proposal.entity_kind,proposal.entity_key,proposal.field)
                           ORDER BY kept_response.family_version DESC LIMIT 1) newest
                       JOIN public.stewardship_submission kept_census
                           ON kept_census.id=public.stewardship_response_census_anchor_v1(previous.id)
                       CROSS JOIN LATERAL (SELECT kept_census.answers #> CASE proposal.entity_kind
                             WHEN 'family' THEN ARRAY['family',proposal.field]
                             ELSE ARRAY['members',proposal.entity_key,proposal.field] END AS value) given
                       WHERE proposal.entity_kind IN ('family','member')
                         AND newest.execution NOT IN ('published','resolved_upstream','resolved_external','cancelled','superseded')
                         AND given.value IS NOT NULL
                         AND public.stewardship_response_comparison_v1(proposal.field,given.value)
                             IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(proposal.field,newest.submitted_value)))
            ORDER BY proposal.entity_kind,proposal.entity_key,proposal.field,history.family_version DESC
        LOOP
            IF prior.execution IN ('published','resolved_upstream','resolved_external','cancelled','superseded') THEN
                CONTINUE;
            END IF;
            -- Strict phase order (#1895): the same answer again for an open
            -- change ParishSoft already holds keeps it as it is, its stage
            -- and decision, until its review and step (the resubmission
            -- rule 1; rule 3 withdraws only an item whose previous answer
            -- ParishSoft does not hold). responses/proposals.py derives the
            -- same; a reviewed form's own rules are above and below.
            IF NOT NEW.reviewed_view AND prior.entity_kind IN ('family','member') AND EXISTS (
                SELECT 1 FROM (SELECT NEW.answers #> CASE prior.entity_kind
                      WHEN 'family' THEN ARRAY['family',prior.field]
                      ELSE ARRAY['members',prior.entity_key,prior.field] END AS value,
                    CASE prior.entity_kind
                      WHEN 'family' THEN public.stewardship_response_household_source_v1(
                          NEW.validation_source_id,NEW.family_id,prior.entity_key,prior.field)
                      ELSE public.stewardship_response_field_source_v1(
                          NEW.validation_source_id,NEW.family_id,prior.entity_key,prior.field) END AS source) held
                WHERE held.value IS NOT NULL AND held.source->'available'='true'::jsonb
                  AND public.stewardship_response_comparison_v1(prior.field,held.value)
                      IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(prior.field,prior.submitted_value)
                  AND public.stewardship_response_comparison_v1(prior.field,held.value)
                      IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(prior.field,held.source->'value')) THEN
                CONTINUE;
            END IF;
            -- A change a reviewed form (#1705) showed, which this response
            -- left as shown, stays as it is (reviewed rule 1): its answer
            -- equals the Family's answer or the reviewer's value the form
            -- showed, or, for an Ignored change the form showed as the
            -- baseline, the response gives no answer for it (a hidden New
            -- Member, a request shown as ParishSoft has the Member) or the
            -- baseline's own value in the form's snapshot.
            IF NEW.reviewed_view AND EXISTS (
                SELECT 1 FROM jsonb_array_elements(NEW.shown_items) shown
                CROSS JOIN LATERAL (SELECT NEW.answers #> CASE prior.entity_kind
                      WHEN 'family' THEN ARRAY['family',prior.field]
                      WHEN 'member' THEN ARRAY['members',prior.entity_key,prior.field]
                      ELSE ARRAY['proposed_members',prior.entity_key] END AS value) given
                WHERE shown->>'stream'='census' AND shown->>'item'=prior.id::text
                  AND CASE shown->>'shown'
                      WHEN 'family' THEN given.value IS NOT NULL
                          AND public.stewardship_response_comparison_v1(prior.field,given.value)
                              IS NOT DISTINCT FROM
                              public.stewardship_response_comparison_v1(prior.field,prior.submitted_value)
                      WHEN 'reviewer' THEN given.value IS NOT NULL AND EXISTS (
                          SELECT 1 FROM public.stewardship_proposal_review edit
                          JOIN public.stewardship_proposed_change edited ON edited.id=edit.proposal_id
                          JOIN public.stewardship_submission edited_response
                              ON edited_response.id=edited.submission_id
                          WHERE edit.id::text=shown->>'decision' AND edit.admin_value_set
                            AND ROW(edited.entity_kind,edited.entity_key,edited.field)
                                =ROW(prior.entity_kind,prior.entity_key,prior.field)
                            AND edited_response.family_id=NEW.family_id
                            AND public.stewardship_response_comparison_v1(prior.field,edit.admin_value)
                                IS NOT DISTINCT FROM
                                public.stewardship_response_comparison_v1(prior.field,given.value))
                      WHEN 'baseline' THEN given.value IS NULL
                          OR (prior.entity_kind='member' AND EXISTS (
                              SELECT 1 FROM (SELECT public.stewardship_response_field_source_v1(
                                  NEW.reviewed_source_id,NEW.family_id,prior.entity_key,prior.field) AS source) b
                              WHERE b.source->'available'='true'::jsonb
                                AND public.stewardship_response_comparison_v1(prior.field,given.value)
                                    IS NOT DISTINCT FROM
                                    public.stewardship_response_comparison_v1(prior.field,b.source->'value')))
                      ELSE false END) THEN
                CONTINUE;
            END IF;
            -- An earlier change of a field whose change the parish added
            -- (#2008) this response left as shown stays as it is, its stage
            -- and decision (an Ignored change it was added in place of stays
            -- Ignored): the answer is the added value of a shown 'parish'
            -- entry naming this Family's addition for the field, not
            -- withdrawn. responses/proposals.py derives the same.
            IF NEW.reviewed_view AND prior.entity_kind IN ('family','member') AND EXISTS (
                SELECT 1 FROM jsonb_array_elements(NEW.shown_items) shown
                JOIN public.stewardship_census_addition addition ON addition.id::text=shown->>'item'
                CROSS JOIN LATERAL (SELECT NEW.answers #> CASE prior.entity_kind
                      WHEN 'family' THEN ARRAY['family',prior.field]
                      ELSE ARRAY['members',prior.entity_key,prior.field] END AS value) given
                WHERE shown->>'stream'='census' AND shown->>'shown'='parish'
                  AND ROW(shown->>'entity',shown->>'key',shown->>'field')
                      =ROW(prior.entity_kind,prior.entity_key,prior.field)
                  AND ROW(addition.entity_kind,addition.entity_key,addition.field)
                      =ROW(prior.entity_kind,prior.entity_key,prior.field)
                  AND addition.family_id=NEW.family_id
                  AND NOT EXISTS (SELECT 1 FROM public.stewardship_census_addition_resolution step
                      WHERE step.addition_id=addition.id AND step.action='withdrawn')
                  AND given.value IS NOT NULL
                  AND public.stewardship_response_comparison_v1(prior.field,given.value)
                      IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(prior.field,addition.value)) THEN
                CONTINUE;
            END IF;
            -- Source removal is not withdrawal of independent terminal work.
            IF prior.entity_kind='member' AND prior.field IN ('moved_household','deceased_status','death_date') THEN
                IF NOT (NEW.answers->'members' OPERATOR(pg_catalog.?) prior.entity_key) THEN CONTINUE; END IF;
                IF prior.field='death_date'
                   AND coalesce(NEW.answers#>ARRAY['members',prior.entity_key,'death_date'],'null'::jsonb)='null'::jsonb
                   AND (SELECT proposal.execution FROM public.stewardship_proposed_change proposal
                       JOIN public.stewardship_submission history ON history.id=proposal.submission_id
                       JOIN public.stewardship_submission previous ON previous.id=NEW.prior_submission_id
                       WHERE history.family_id=NEW.family_id AND history.campaign_id=NEW.campaign_id
                         AND history.mode=NEW.mode
                         AND history.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
                         AND history.family_version<=previous.family_version
                         AND proposal.entity_kind='member' AND proposal.entity_key=prior.entity_key
                         AND proposal.field='deceased_status'
                       ORDER BY history.family_version DESC LIMIT 1)
                       IN ('published','resolved_upstream','resolved_external') THEN CONTINUE; END IF;
            END IF;
            RAISE EXCEPTION 'New census response must reconcile earlier census work' USING ERRCODE='23514';
        END LOOP;
    END IF;
    -- Additional information, among the answers this response belongs to:
    -- live ones, or its own Testing rehearsal's (#3151).
    BEGIN
        SELECT answers->>'additional_information' INTO latest_text
        FROM public.stewardship_submission WHERE family_id=NEW.family_id AND mode=NEW.mode
          AND rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
        ORDER BY family_version DESC LIMIT 1;
        IF (SELECT count(*) FROM public.stewardship_additional_information item
            JOIN public.stewardship_submission response ON response.id=item.submission_id
            WHERE response.family_id=NEW.family_id AND item.disposition='current_actionable'
              AND response.mode=NEW.mode
              AND response.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id)
            <> (CASE WHEN latest_text='' THEN 0 ELSE 1 END)
           OR EXISTS (SELECT 1 FROM public.stewardship_additional_information item
               JOIN public.stewardship_submission response ON response.id=item.submission_id
               WHERE response.family_id=NEW.family_id AND item.disposition='current_actionable'
                 AND response.mode=NEW.mode
                 AND response.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
                 AND item.text IS DISTINCT FROM latest_text)
           OR (NEW.answers->>'additional_information'<>''
               AND NEW.answers->>'additional_information' IS DISTINCT FROM (
                   SELECT answers->>'additional_information' FROM public.stewardship_submission
                   WHERE id=NEW.prior_submission_id)
               AND NOT EXISTS (SELECT 1 FROM public.stewardship_additional_information
                   WHERE submission_id=NEW.id)) THEN
            RAISE EXCEPTION 'Response requires atomic follow-up derivation' USING ERRCODE='23514';
        END IF;
        SELECT answers->>'additional_information' INTO prior_text
        FROM public.stewardship_submission WHERE id=NEW.prior_submission_id;
        -- A Testing response from before migration 0238 made no request:
        -- while its Family's rehearsal has none, its text reads as none, so
        -- the Family's next response makes the request
        -- (responses/followup.py derives the same).
        IF NEW.mode='test' AND NOT EXISTS (
            SELECT 1 FROM public.stewardship_additional_information item
            JOIN public.stewardship_submission history ON history.id=item.submission_id
            WHERE history.family_id=NEW.family_id AND history.mode=NEW.mode
              AND history.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
              AND history.family_version<NEW.family_version) THEN
            prior_text := '';
        END IF;
        IF NEW.answers->>'additional_information'=coalesce(prior_text,'') THEN
            IF EXISTS (SELECT 1 FROM public.stewardship_additional_information WHERE submission_id=NEW.id) THEN
                RAISE EXCEPTION 'Repeated text must preserve existing follow-up history' USING ERRCODE='23514';
            END IF;
        ELSIF coalesce(prior_text,'')<>'' THEN
            -- Check the actual historical transition, not only the latest queue
            -- selection: a replacement is supersession, never a withdrawal.
            SELECT item.* INTO prior_followup
            FROM public.stewardship_additional_information item
            JOIN public.stewardship_submission history ON history.id=item.submission_id
            JOIN public.stewardship_submission previous ON previous.id=NEW.prior_submission_id
            WHERE history.family_id=NEW.family_id AND history.mode=NEW.mode
              AND history.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
              AND history.family_version<=previous.family_version
            ORDER BY history.family_version DESC LIMIT 1;
            SELECT id INTO replacement_id FROM public.stewardship_additional_information WHERE submission_id=NEW.id;
            IF prior_followup.id IS NULL OR prior_followup.text IS DISTINCT FROM prior_text
               OR prior_followup.disposition IS DISTINCT FROM
                    (CASE WHEN NEW.answers->>'additional_information'='' THEN 'withdrawn' ELSE 'superseded' END)
               OR prior_followup.replacement_id IS DISTINCT FROM replacement_id THEN
                RAISE EXCEPTION 'Follow-up replacement requires exact linked history' USING ERRCODE='23514';
            END IF;
        END IF;
    END;
    RETURN NULL;
END;
$$;

-- A decision on an Additional information request. Newest definition:
-- 0158_ignored_note_optional.sql.
CREATE OR REPLACE FUNCTION public.stewardship_information_revision_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE item stewardship_additional_information%ROWTYPE;
        prior stewardship_information_revision%ROWTYPE; campaign uuid;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Staff follow-up history is immutable' USING ERRCODE='23514';
    END IF;
    PERFORM pg_advisory_xact_lock(736220,1);
    SELECT * INTO item FROM stewardship_additional_information WHERE id=NEW.item_id FOR UPDATE;
    SELECT campaign_id INTO campaign FROM stewardship_submission WHERE id=item.submission_id
        AND public.stewardship_answers_open_v1(rehearsal_epoch_id,campaign_id);
    -- Every revision states its review decision (#1685); a CHECK ties it to
    -- the follow-up flags.
    IF item.id IS NULL OR campaign IS NULL
       OR NOT stewardship_export_authorized_v1(NEW.actor_id)
       OR NOT stewardship_export_admitted_v1(campaign,true)
       OR NEW.expected_version IS DISTINCT FROM item.version
       OR NEW.expected_version>=9223372036854775807 OR length(NEW.notes)>5000
       OR (item.followed_up_at IS NOT NULL AND NOT NEW.followed_up AND NOT NEW.confirm_clear)
       OR NEW.review_decision IS NULL
    THEN RAISE EXCEPTION 'Staff follow-up change lacks current authority/version'
        USING ERRCODE='23514'; END IF;
    SELECT * INTO prior FROM stewardship_information_revision
        WHERE item_id=item.id ORDER BY expected_version DESC LIMIT 1;
    -- An Ignored request leaves Ignored, whether back to review or
    -- straight to follow-up, with an optional note, as every decision
    -- takes one (#1889).
    -- Leaving Handled (a completed follow-up cleared, whether by the
    -- worklist's Back to review or the command line's clear) undoes a
    -- terminal step, which needs a new note saying why (#1840).
    IF item.followed_up_at IS NOT NULL AND NOT NEW.followed_up
       AND (NEW.notes !~ '\S' OR NEW.notes=prior.notes)
    THEN RAISE EXCEPTION 'Undoing a handled request needs a note'
        USING ERRCODE='23514'; END IF;
    -- The worklist's undo also keeps the Accept (To handle: accepted,
    -- follow-up needed, not followed up; responses.information.recorded),
    -- but this guard cannot require that: pk-admin's followup
    -- information-update records the same revision, with the same
    -- confirm_clear, and may clear a completed follow-up with Follow-up
    -- needed off, back to To review, as the admin automation spec says.
    -- Nothing in a revision tells the two apart, so the service holds the
    -- worklist's destination.
    -- Only a request To review (or already Ignored) is ignored: one whose
    -- follow-up is needed or done goes back to review first.
    IF NEW.review_decision='ignored'
       AND (item.follow_up_needed OR item.followed_up_at IS NOT NULL)
    THEN RAISE EXCEPTION 'Only a request to review can be ignored'
        USING ERRCODE='23514'; END IF;
    -- Attribution is database-owned. Notes-only edits preserve who completed the
    -- work and when; clearing removes the current projection, never old history.
    NEW.created_at:=statement_timestamp();
    NEW.followed_up_at:=NULL;
    NEW.followed_up_by_id:=NULL;
    IF NEW.followed_up THEN
        IF item.followed_up_at IS NOT NULL THEN
            IF prior.followed_up_at IS DISTINCT FROM item.followed_up_at
               OR prior.followed_up_by_id IS NULL THEN
                RAISE EXCEPTION 'Follow-up attribution history is unavailable' USING ERRCODE='23514';
            END IF;
            NEW.followed_up_at:=prior.followed_up_at;
            NEW.followed_up_by_id:=prior.followed_up_by_id;
        ELSE
            NEW.followed_up_at:=NEW.created_at;
            NEW.followed_up_by_id:=NEW.actor_id;
        END IF;
    END IF;
    RETURN NEW;
END $$;

-- stewardship_information_report_v3: stewardship_information_report_v2 (0197)
-- with the answers scope.
CREATE FUNCTION public.stewardship_information_report_v3(
    campaign uuid, parameters jsonb, answers_mode text, answers_epoch uuid,
    page_number integer DEFAULT NULL,
    item_uuid uuid DEFAULT NULL, page_size integer DEFAULT 50
) RETURNS jsonb LANGUAGE plpgsql STABLE
-- JIT compilation costs seconds per call at parish size and saves nothing
-- here, as in the directory report. search_path stays first so the proconfig
-- order matches an ALTER FUNCTION ... SET jit TO off on an installed database.
SET search_path TO pg_catalog,public,pg_temp
SET jit TO off AS $$
DECLARE f jsonb:=parameters->'filters'; answer jsonb;
BEGIN
    IF jsonb_typeof(parameters) IS DISTINCT FROM 'object'
       OR NOT parameters OPERATOR(pg_catalog.?&) ARRAY['filters','history']
       OR parameters-ARRAY['filters','history']<>'{}'::jsonb
       OR jsonb_typeof(parameters->'history') IS DISTINCT FROM 'boolean'
       OR jsonb_typeof(f) IS DISTINCT FROM 'object'
       OR NOT f OPERATOR(pg_catalog.?&) ARRAY['search','disposition','needed','completed','start','end','sort','zone']
       OR f-ARRAY['search','disposition','needed','completed','start','end','sort','zone']<>'{}'::jsonb
       OR EXISTS(SELECT 1 FROM jsonb_each(f) WHERE jsonb_typeof(value)<>'string')
       OR length(f->>'search')>200
       OR f->>'disposition' NOT IN ('current_actionable','superseded','withdrawn','all')
       OR f->>'needed' NOT IN ('any','yes','no')
       OR f->>'completed' NOT IN ('any','yes','no')
       OR f->>'sort' NOT IN ('newest','oldest','name','name_desc','duid','duid_desc')
       OR (page_number IS NOT NULL AND page_number NOT BETWEEN 1 AND 10000)
       OR page_size IS NULL OR page_size NOT BETWEEN 1 AND 100
    THEN RAISE EXCEPTION 'Invalid information report parameters' USING ERRCODE='23514'; END IF;
    -- Python validates the same canonical dates before reaching SQL. The SQL
    -- owner also rejects alternate spellings on direct restricted-role writes.
    IF (f->>'start'<>'' AND (f->>'start')::date::text<>f->>'start')
       OR (f->>'end'<>'' AND (f->>'end')::date::text<>f->>'end')
       OR (f->>'start'<>'' AND f->>'end'<>'' AND f->>'start'>f->>'end')
       -- Days are the viewer's browser zone (#558): required with a date,
       -- and always one the server's time zone catalog knows.
       OR ((f->>'start'<>'' OR f->>'end'<>'') AND f->>'zone'='')
       OR (f->>'zone'<>'' AND NOT EXISTS(SELECT 1 FROM pg_timezone_names WHERE name=stewardship_timezone_name_v1(f->>'zone')))
    THEN RAISE EXCEPTION 'Invalid information report interval' USING ERRCODE='23514'; END IF;

    WITH selected AS MATERIALIZED (
        SELECT c.id,cc.name,cc.timezone,cc.id AS timezone_configuration_id,
            sc.snapshot_id AS source_id,ss.generation AS source_generation,
            ss.promoted_at AS source_as_of,statement_timestamp() AS observed_at
        FROM stewardship_campaign c
        JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id
        JOIN stewardship_source_current sc ON sc.singleton
        JOIN stewardship_source_snapshot ss ON ss.id=sc.snapshot_id
            AND ss.state='promoted' AND ss.compacted_at IS NULL
        WHERE c.id=campaign
    ), history AS MATERIALIZED (
        SELECT stewardship_weekly_history_v1(id,
            CASE WHEN answers_mode='live' THEN 'production' ELSE 'testing' END,
            answers_epoch) AS value FROM selected
    ), rows AS MATERIALIZED (
        SELECT i.id,i.version,i.text,i.disposition,i.replacement_id,
            i.follow_up_needed,i.followed_up_at,r.followed_up_by_id,
            coalesce(u.email,'Former portal user') AS completed_by,
            coalesce(r.notes,'') AS notes,s.submitted_at,fam.family_duid,
            coalesce(nullif(btrim(p.canonical::jsonb->>'lastName'),''),
                nullif(btrim(p.canonical::jsonb->>'mailingName'),''),
                nullif(btrim(concat_ws(' ',
                    nullif(btrim(p.canonical::jsonb->>'firstName'),''),
                    nullif(btrim(p.canonical::jsonb->>'lastName'),''))),''),
                -- No name (NULL) for a Family the data no longer has: the
                -- page shows its ParishSoft status badge alone, and it sorts
                -- after the names (#1216). A present Family without a usable
                -- name reads so.
                CASE WHEN p.id IS NOT NULL THEN 'Name not recorded in ParishSoft' END)
                AS family_name,
            -- The surname that leads the shown name, as Python names it
            -- (migration 0045's shared functions); family_name above keeps
            -- its own trim for the returned rows.
            stewardship_family_surname_v1(p.canonical::jsonb,
                CASE WHEN p.id IS NOT NULL THEN 'Name not recorded in ParishSoft' END) AS surname,
            -- Whether surname is the Family's own lastName, not a stand-in for
            -- a blank one (family_names.family_last_name): without one, the
            -- heads' own surnames lead the shown name (#2320).
            stewardship_family_last_name_v1(p.canonical::jsonb)<>'' AS surname_recorded,
            CASE WHEN jsonb_typeof(p.canonical::jsonb->'active_head_duids')='array'
                THEN p.canonical::jsonb->'active_head_duids' END AS head_duids,
            -- Whether the Family is still one of the campaign's Families
            -- (NULL when it is not in the data), for its status badge (#1216,
            -- #1393): its portal_eligible, the eligibility the Response
            -- dashboard and Financial stewardship read (#2335). Under a
            -- Families rule that is "matches the rule"; under the legacy
            -- rule, ParishSoft's active and registered at the parish.
            CASE WHEN jsonb_typeof(p.canonical::jsonb->'portal_eligible')='boolean'
                THEN (p.canonical::jsonb->'portal_eligible')::boolean END AS active,
            h.value->'reported' OPERATOR(pg_catalog.?) i.id::text AS previously_reported,
            h.value->'corrected' OPERATOR(pg_catalog.@>)
                jsonb_build_array(jsonb_build_array(i.id::text,i.disposition))
                AS correction_resolved
        FROM selected x CROSS JOIN history h
        JOIN stewardship_submission s ON s.campaign_id=x.id AND s.mode=answers_mode
            AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
        JOIN stewardship_additional_information i ON i.submission_id=s.id
        JOIN stewardship_family_campaign fam ON fam.id=s.family_id
        LEFT JOIN stewardship_snapshot_family m
            ON m.snapshot_id=x.source_id AND m.source_key=fam.family_duid::text
        LEFT JOIN stewardship_source_family p ON p.id=m.payload_id
        LEFT JOIN LATERAL (
            SELECT notes,followed_up_by_id FROM stewardship_information_revision
            WHERE item_id=i.id ORDER BY expected_version DESC LIMIT 1) r ON true
        LEFT JOIN stewardship_portal_user u ON u.id=r.followed_up_by_id
        WHERE (item_uuid IS NULL OR i.id=item_uuid)
          -- From local midnight of the first day to local midnight after the
          -- last, in the viewer's zone; a DST day is 23 or 25 hours long.
          -- Each bound is a scalar subquery, so it is computed once per call.
          AND (f->>'start'='' OR s.submitted_at>=(SELECT
              stewardship_browser_day_start_v1((f->>'start')::date,f->>'zone')))
          AND (f->>'end'='' OR s.submitted_at<(SELECT
              stewardship_browser_day_start_v1((f->>'end')::date+1,f->>'zone')))
    ), head_names AS MATERIALIZED (
        -- Each Family's active heads as the shown name lists them, in DUID
        -- order (stewardship_family_head_part_v1), so search and sort match
        -- what the page shows (#960). One set-based join over each Family's
        -- heads, skipped when neither a search nor a name sort reads the name.
        SELECT r.family_duid,array_agg(
                stewardship_family_head_part_v1(sm.canonical::jsonb,r.surname)
                ORDER BY h.head::bigint) AS parts
        FROM (SELECT DISTINCT family_duid,surname,head_duids FROM rows) r
        CROSS JOIN selected x
        CROSS JOIN LATERAL jsonb_array_elements_text(r.head_duids) h(head)
        JOIN stewardship_snapshot_member mm
            ON mm.snapshot_id=x.source_id AND mm.source_key=h.head
        JOIN stewardship_source_member sm ON sm.id=mm.payload_id
        WHERE f->>'search'<>'' OR f->>'sort' IN ('name','name_desc')
        GROUP BY r.family_duid
    ), named AS MATERIALIZED (
        -- "Surname, A and B" (family_names.family_heads_name).
        SELECT r.*,stewardship_family_heads_name_v2(r.surname,r.surname_recorded,n.parts)
            AS display_name
        FROM rows r LEFT JOIN head_names n ON n.family_duid=r.family_duid
    ), filtered AS MATERIALIZED (
        SELECT * FROM named WHERE (f->>'disposition'='all' OR disposition=f->>'disposition')
          AND (f->>'needed'='any' OR follow_up_needed=(f->>'needed'='yes'))
          AND (f->>'completed'='any' OR (followed_up_at IS NOT NULL)=(f->>'completed'='yes'))
          -- Search matches the shown name, which names every head's
          -- surname, and the Family surname (or its stand-in), which it
          -- may not (#2320).
          AND (f->>'search'='' OR position(lower(f->>'search') IN lower(display_name))>0
            OR position(lower(f->>'search') IN lower(surname))>0
            OR position(f->>'search' IN family_duid::text)>0
            OR position(lower(f->>'search') IN lower(text))>0
            OR position(lower(f->>'search') IN lower(notes))>0)
    ), ordered AS (
        -- A name sort orders by surname, then the whole shown name, as the
        -- directory does; the item id is the unique tiebreak.
        SELECT *,row_number() OVER (ORDER BY
            CASE WHEN f->>'sort'='newest' THEN submitted_at END DESC,
            CASE WHEN f->>'sort'='oldest' THEN submitted_at END,
            CASE WHEN f->>'sort'='name' THEN lower(surname) END,
            CASE WHEN f->>'sort'='name' THEN lower(display_name) END,
            CASE WHEN f->>'sort'='name_desc' THEN lower(surname) END DESC,
            CASE WHEN f->>'sort'='name_desc' THEN lower(display_name) END DESC,
            CASE WHEN f->>'sort'='duid' THEN family_duid END,
            CASE WHEN f->>'sort'='duid_desc' THEN family_duid END DESC,id) AS ordinal
        FROM filtered
    ), page AS (
        SELECT * FROM ordered ORDER BY ordinal
        LIMIT CASE WHEN page_number IS NULL THEN NULL ELSE page_size END
        OFFSET CASE WHEN page_number IS NULL THEN 0 ELSE (page_number-1)*page_size END
    ), detached AS (
        -- The shown name and heads only order and search; the page and an
        -- export capture keep the row they always had.
        SELECT ordinal,to_jsonb(page)-ARRAY['ordinal','head_duids','surname',
            'surname_recorded','display_name']
            || jsonb_build_object('history',
            CASE WHEN (parameters->>'history')::boolean THEN coalesce((
                SELECT jsonb_agg(jsonb_build_object(
                    'version',r.expected_version+1,'created_at',r.created_at,
                    'actor_id',r.actor_id,'actor_label',coalesce(a.email,'Former portal user'),
                    'follow_up_needed',r.follow_up_needed,'followed_up',r.followed_up,
                    'followed_up_at',r.followed_up_at,'followed_up_by_id',r.followed_up_by_id,
                    'completed_by',coalesce(u.email,'Former portal user'),'notes',r.notes)
                    ORDER BY r.expected_version)
                FROM stewardship_information_revision r
                LEFT JOIN stewardship_portal_user a ON a.id=r.actor_id
                LEFT JOIN stewardship_portal_user u ON u.id=r.followed_up_by_id
                WHERE r.item_id=page.id AND r.expected_version<page.version
            ),'[]'::jsonb) ELSE '[]'::jsonb END) AS value FROM page
    )
    SELECT jsonb_build_object('metadata',to_jsonb(x),
        'total',(SELECT count(*) FROM filtered),
        -- Every matching request by its follow-up state, for the page's
        -- Follow-up status chart (#720): completed, or not yet completed
        -- with follow-up marked needed or not. The three add up to total.
        'counts',(SELECT jsonb_build_object(
            'completed',count(*) FILTER (WHERE followed_up_at IS NOT NULL),
            'needed_open',count(*) FILTER (WHERE followed_up_at IS NULL AND follow_up_needed),
            'not_needed_open',count(*) FILTER (WHERE followed_up_at IS NULL AND NOT follow_up_needed))
            FROM filtered),
        'rows',coalesce((SELECT jsonb_agg(value ORDER BY ordinal) FROM detached),'[]'::jsonb))
    INTO answer FROM selected x;
    RETURN answer;
END $$;

-- The live requests, as before; one body reads both.
CREATE OR REPLACE FUNCTION public.stewardship_information_report_v2(
    campaign uuid, parameters jsonb, page_number integer DEFAULT NULL,
    item_uuid uuid DEFAULT NULL, page_size integer DEFAULT 50
) RETURNS jsonb LANGUAGE plpgsql STABLE
-- JIT off, as in every report function (#277).
SET search_path TO pg_catalog,public,pg_temp
SET jit TO off AS $$
BEGIN
    RETURN public.stewardship_information_report_v3(
        campaign,parameters,'live',NULL,page_number,item_uuid,page_size);
END $$;

-- stewardship_report_email_requests_v3 (0236): a rehearsal's open requests,
-- read as v2 reads the live ones, from the stored requests its responses
-- make since this file. A text sent before it made none, so for a Family
-- with no stored request in the rehearsal that text is still read from the
-- answers, as the Additional information page reads it
-- (reports/information_testing.py): the Family's latest change of the text,
-- unless it cleared it, To review. A decision on a stored request counts as
-- it does on a live one: Ignored and Handled ones are left out, and an
-- accepted one is To handle.
CREATE OR REPLACE FUNCTION public.stewardship_report_email_requests_v3(campaign uuid, source uuid,
    as_of timestamptz, epoch uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path TO pg_catalog, public, pg_temp AS $$
BEGIN
    IF session_user NOT IN ('pk_stewardship_web','pk_stewardship_worker')
       AND NOT pg_has_role(session_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE') THEN
        RAISE EXCEPTION 'Only the web and worker logins read a Testing report''s requests'
            USING ERRCODE='42501';
    END IF;
    RETURN (WITH stored AS (
        -- The rehearsal's stored requests that are open, as v2's live ones.
        SELECT i.id,s.family_id,s.submitted_at,i.text,
            CASE WHEN i.follow_up_needed THEN 'to_handle' ELSE 'to_review' END AS stage
        FROM public.stewardship_submission s
        JOIN public.stewardship_additional_information i ON i.submission_id=s.id
        WHERE s.campaign_id=$1 AND s.mode='test' AND s.rehearsal_epoch_id=$4
          AND s.submitted_at<=$3
          AND i.disposition='current_actionable' AND i.followed_up_at IS NULL
          AND (i.follow_up_needed OR NOT coalesce((
              SELECT coalesce(r.review_decision,'ignored')='ignored'
              FROM public.stewardship_information_revision r WHERE r.item_id=i.id
              ORDER BY r.expected_version DESC LIMIT 1),false))
    ), answers AS (
        -- The responses of each Family with no stored request in the
        -- rehearsal, each text beside the one before it.
        SELECT s.id,s.family_id,s.family_version,s.submitted_at,
            coalesce(s.answers->>'additional_information','') AS text,
            lag(coalesce(s.answers->>'additional_information',''),1,'') OVER (
                PARTITION BY s.family_id ORDER BY s.family_version) AS previous
        FROM public.stewardship_submission s
        WHERE s.campaign_id=$1 AND s.mode='test' AND s.rehearsal_epoch_id=$4
          AND NOT EXISTS(SELECT 1 FROM public.stewardship_additional_information i
              JOIN public.stewardship_submission o ON o.id=i.submission_id
              WHERE o.family_id=s.family_id AND o.mode='test' AND o.rehearsal_epoch_id=$4)
    ), latest AS (
        -- Each such Family's last change of the text; a blank one withdrew it.
        SELECT DISTINCT ON (a.family_id) a.* FROM answers a WHERE a.text<>a.previous
        ORDER BY a.family_id,a.family_version DESC
    ), listed AS (
        SELECT id,family_id,submitted_at,text,stage FROM stored
        UNION ALL
        SELECT id,family_id,submitted_at,text,'to_review' FROM latest
        WHERE text<>'' AND submitted_at<=$3
    ), items AS (
        SELECT o.id,f.family_duid,o.submitted_at,o.text,o.stage,
            coalesce(nullif(btrim(p.canonical::jsonb->>'lastName'),''),
                nullif(btrim(p.canonical::jsonb->>'mailingName'),''),
                nullif(btrim(concat_ws(' ',
                    nullif(btrim(p.canonical::jsonb->>'firstName'),''),
                    nullif(btrim(p.canonical::jsonb->>'lastName'),''))),''),
                CASE WHEN p.id IS NULL THEN 'Not in ParishSoft'
                    ELSE 'Name not recorded in ParishSoft' END) AS family_name
        FROM listed o
        JOIN public.stewardship_family_campaign f ON f.id=o.family_id
        LEFT JOIN public.stewardship_snapshot_family m ON m.snapshot_id=$2
            AND m.source_key=f.family_duid::text
        LEFT JOIN public.stewardship_source_family p ON p.id=m.payload_id
    ) SELECT coalesce(jsonb_agg(jsonb_build_array(items.id,items.family_duid,items.family_name,
        items.submitted_at,items.text,items.stage) ORDER BY items.submitted_at,items.id),'[]'::jsonb)
        FROM items);
END $$;
-- CREATE OR REPLACE keeps the owner and grants; the definer is declared above
-- and repeated here, as for every replaced definer function.
ALTER FUNCTION public.stewardship_report_email_requests_v3(uuid, uuid, timestamptz, uuid) SECURITY DEFINER;

-- stewardship_information_export_capture_v2 (0237): a Testing export's rows
-- are the rehearsal's stored requests, and a text sent before this file only
-- for a Family with no stored request in the rehearsal. The rest is 0237's.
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
    -- Filters with a zone are browser-local days (#558); without one they are
    -- the campaign-zone days of a release from before 0064 (a rollback).
    NEW.document:=CASE WHEN NEW.parameters->'filters' OPERATOR(pg_catalog.?) 'zone'
        THEN stewardship_information_report_v2(NEW.campaign_id,NEW.parameters)
        ELSE stewardship_information_report_v1(NEW.campaign_id,NEW.parameters) END;
    IF NEW.document IS NULL THEN
        RAISE EXCEPTION 'Information export inputs are unavailable' USING ERRCODE='23514';
    END IF;
    NEW.source_id:=(NEW.document->'metadata'->>'source_id')::uuid;
    NEW.row_count:=(NEW.document->>'total')::integer;
    RETURN NEW;
END $$;

DO $check$
BEGIN
    -- The three scoped selections, once each, with their originals' owner,
    -- grants, settings and rights; the two pledge ones also without JIT.
    IF (SELECT count(*) FROM (VALUES
            ('stewardship_pledge_review_states_v2','stewardship_pledge_review_states_v1',
             'campaign_uuid uuid, answers_mode text, answers_epoch uuid, family_uuid uuid',
             ARRAY['jit=off']),
            ('stewardship_pledge_stages_v2','stewardship_pledge_stages_v1',
             'campaign_uuid uuid, answers_mode text, answers_epoch uuid, family_uuid uuid',
             ARRAY['jit=off']),
            ('stewardship_information_report_v3','stewardship_information_report_v2',
             'campaign uuid, parameters jsonb, answers_mode text, answers_epoch uuid, '
             'page_number integer, item_uuid uuid, page_size integer','{}'::text[])
        ) w(name,twin,arguments,added)
        JOIN pg_proc p ON p.proname=w.name
            AND p.pronamespace='public'::regnamespace
        JOIN pg_proc t ON t.proname=w.twin AND t.pronamespace='public'::regnamespace
        WHERE pg_get_function_identity_arguments(p.oid)=w.arguments
        HAVING bool_and(NOT p.prosecdef AND p.provolatile='s'
            AND p.proconfig IS NOT DISTINCT FROM t.proconfig||w.added AND p.proowner=t.proowner
            AND p.proacl IS NOT DISTINCT FROM t.proacl
            AND p.prorettype=t.prorettype)) IS DISTINCT FROM 3
    THEN
        RAISE EXCEPTION 'Migration 0238: a scoped selection is not installed as declared';
    END IF;
    -- Each replaced guard and selection reads one answers scope as many
    -- times as declared, asks 0235's rule where it admits a decision, and
    -- nowhere reads live answers only (a submission's selectors, its first
    -- check, are live ones').
    IF (SELECT count(*) FROM (VALUES
            -- name, scoped reads, asks of the rule, live-only reads
            ('stewardship_pledge_review_states_v2',4,0,0),
            ('stewardship_pledge_stages_v2',10,0,0),
            ('stewardship_pledge_review_states_v1',0,0,0),
            ('stewardship_pledge_stages_v1',0,0,0),
            ('stewardship_pledge_review_guard_v1',0,1,0),
            ('stewardship_pledge_refresh_items_v2',0,1,0),
            ('stewardship_pledge_open_check_guard_v1',0,0,0),
            ('stewardship_pledge_review_watermark_v1',0,0,1),
            ('stewardship_financial_report_v2',3,0,0),
            ('stewardship_limitation_in_force_v1',1,0,0),
            ('stewardship_limitation_review_guard_v1',2,1,0),
            ('stewardship_limitations_report_v3',3,0,0),
            ('stewardship_limitations_report_v2',0,0,0),
            ('stewardship_response_derived_guard_v1',5,0,0),
            ('stewardship_response_successor_v1',3,0,0),
            ('stewardship_submission_effects_v1',9,0,3),
            ('stewardship_information_revision_guard_v1',0,1,0),
            ('stewardship_information_report_v3',1,0,0),
            ('stewardship_information_report_v2',0,0,0)
        ) expected(name, scoped, asked, live)
        JOIN pg_proc p ON p.proname=expected.name
            AND p.pronamespace='public'::regnamespace
        WHERE (SELECT count(*) FROM regexp_matches(p.prosrc,
                'rehearsal_epoch_id\s*(IS NOT DISTINCT FROM|=\s*response\.)','g'))=expected.scoped
          AND (SELECT count(*) FROM regexp_matches(p.prosrc,
                'public\.stewardship_answers_open_v1\(','g'))=expected.asked
          AND (SELECT count(*) FROM regexp_matches(p.prosrc,
                '\mmode\s*(=|<>)\s*''live''','g'))=expected.live)<>19
    THEN
        RAISE EXCEPTION 'Migration 0238: a review guard or selection is not installed as declared';
    END IF;
    -- The live selections read live answers through the scoped ones, a
    -- Family's response in the scope and a pledge's latest decision are
    -- found per Family, a check is of its own response's pledge, and a
    -- decision is numbered after every other.
    IF (SELECT count(*) FROM pg_proc p WHERE p.pronamespace='public'::regnamespace
        AND CASE p.proname
            WHEN 'stewardship_pledge_review_states_v1' THEN p.prosrc ~
                'stewardship_pledge_review_states_v2\(\s*campaign_uuid,''live'',NULL,family_uuid\)'
            WHEN 'stewardship_pledge_stages_v1' THEN p.prosrc ~
                'stewardship_pledge_stages_v2\(\s*campaign_uuid,''live'',NULL,family_uuid\)'
            WHEN 'stewardship_pledge_review_states_v2' THEN p.prosrc LIKE
                '%WHERE r.family_id=c.family_id%ORDER BY r.sequence DESC LIMIT 1) l ON true%'
                AND p.prosrc LIKE
                '%JOIN LATERAL (SELECT s.id FROM stewardship_submission s%LIMIT 1) s ON true%'
            WHEN 'stewardship_pledge_stages_v2' THEN p.prosrc ~
                'stewardship_pledge_review_states_v2\(\s*campaign_uuid,answers_mode,answers_epoch,family_uuid\)'
            WHEN 'stewardship_financial_report_v2' THEN p.prosrc ~
                'stewardship_pledge_review_states_v2\(\s*x\.id,answers_mode,answers_epoch,NULL\)'
                AND p.prosrc LIKE
                '%JOIN LATERAL (SELECT s.* FROM stewardship_submission s%LIMIT 1) s ON true%'
                AND p.prosrc LIKE
                '%JOIN LATERAL (SELECT first.submitted_at FROM stewardship_submission first%LIMIT 1) first ON true%'
            WHEN 'stewardship_pledge_review_guard_v1' THEN p.prosrc ~
                'stewardship_pledge_stages_v2\(\s*family\.campaign_id,response\.mode,response\.rehearsal_epoch_id,NEW\.family_id\)'
            WHEN 'stewardship_pledge_refresh_items_v2' THEN p.prosrc ~
                'stewardship_pledge_stages_v2\(\s*c\.campaign,c\.answers_mode,c\.answers_epoch,c\.family\)'
            WHEN 'stewardship_pledge_open_check_guard_v1' THEN p.prosrc LIKE
                '%WHERE i.submission_id=NEW.submission_id;%'
            WHEN 'stewardship_limitations_report_v2' THEN p.prosrc LIKE
                '%stewardship_limitations_report_v3(campaign_uuid,parameters,''live'',NULL)%'
            WHEN 'stewardship_limitations_report_v3' THEN
                (SELECT count(*) FROM regexp_matches(p.prosrc,
                    'max\(n\.expected_version\)\+1','g'))=2
                AND p.prosrc LIKE
                '%JOIN LATERAL (SELECT s.id,s.submitted_at,s.answers FROM stewardship_submission s%LIMIT 1) s ON true%'
            WHEN 'stewardship_limitation_review_guard_v1' THEN p.prosrc LIKE
                '%NEW.expected_version IS DISTINCT FROM decisions%'
            WHEN 'stewardship_response_derived_guard_v1' THEN p.prosrc LIKE
                '%Follow-up requires the submitted text%'
            WHEN 'stewardship_information_report_v2' THEN p.prosrc ~
                'stewardship_information_report_v3\(\s*campaign,parameters,''live'',NULL,page_number,item_uuid,page_size\)'
            ELSE false END)<>13
    THEN
        RAISE EXCEPTION 'Migration 0238: a selection is not joined to its scope as declared';
    END IF;
    -- Each whole selection still plans and runs (a column or function it
    -- names that is missing fails here): a campaign that does not exist has
    -- nothing to read.
    IF EXISTS (SELECT 1 FROM public.stewardship_pledge_stages_v2(
            '00000000-0000-0000-0000-000000000000','test',
            '00000000-0000-0000-0000-000000000000',NULL))
       OR EXISTS (SELECT 1 FROM public.stewardship_pledge_stages_v1(
            '00000000-0000-0000-0000-000000000000',NULL))
       OR public.stewardship_limitations_report_v2('00000000-0000-0000-0000-000000000000',
            '{"search":"","show":"any"}'::jsonb) IS DISTINCT FROM '{"unavailable":true}'::jsonb
       OR public.stewardship_information_report_v2('00000000-0000-0000-0000-000000000000',
            '{"filters":{"search":"","disposition":"all","needed":"any","completed":"any",
              "start":"","end":"","sort":"newest","zone":""},"history":false}'::jsonb) IS NOT NULL
    THEN
        RAISE EXCEPTION 'Migration 0238: a selection does not read as declared';
    END IF;
    -- A Testing report's requests and a Testing information export's rows
    -- are the rehearsal's stored requests, with a text sent before 0238
    -- only for a Family that has none; the requests read keeps its rights.
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_report_email_requests_v3(uuid,uuid,timestamptz,uuid)')
          AND p.prosecdef AND p.proacl IS NOT NULL
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND strpos(p.prosrc,'JOIN public.stewardship_additional_information i ON i.submission_id=s.id')>0
          AND strpos(p.prosrc,'WHERE o.family_id=s.family_id AND o.mode=''test'' AND o.rehearsal_epoch_id=$4')>0
          AND strpos(p.prosrc,'ON i.submission_id=l.id')=0)
       OR NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_information_export_capture_v2()')
          AND NOT p.prosecdef
          AND strpos(p.prosrc,'s.rehearsal_epoch_id=stewardship_export_rehearsal_v1(NEW.parameters)')>0
          AND strpos(p.prosrc,'AND o.rehearsal_epoch_id=s.rehearsal_epoch_id)))))')>0
          AND strpos(p.prosrc,'stewardship_information_report_v2(NEW.campaign_id,NEW.parameters)')>0)
    THEN
        RAISE EXCEPTION 'Migration 0238: a reader of Testing requests is not installed as declared';
    END IF;
    IF current_setting('stewardship.migration_0238_acl') IS DISTINCT FROM (
    SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
        ORDER BY p.proname),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN (
        'stewardship_pledge_review_states_v1',
        'stewardship_pledge_stages_v1',
        'stewardship_pledge_review_guard_v1',
        'stewardship_pledge_refresh_items_v2',
        'stewardship_pledge_open_check_guard_v1',
        'stewardship_pledge_review_watermark_v1',
        'stewardship_financial_report_v2',
        'stewardship_limitation_in_force_v1',
        'stewardship_limitation_review_guard_v1',
        'stewardship_limitations_report_v3',
        'stewardship_limitations_report_v2',
        'stewardship_response_derived_guard_v1',
        'stewardship_response_successor_v1',
        'stewardship_submission_effects_v1',
        'stewardship_information_revision_guard_v1',
        'stewardship_information_report_v2',
        'stewardship_report_email_requests_v3',
        'stewardship_information_export_capture_v2')) THEN
        RAISE EXCEPTION 'Migration 0238: a replaced function''s owner, grants, settings or rights changed';
    END IF;
END
$check$;
