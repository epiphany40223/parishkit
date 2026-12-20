-- Frozen forward migration file 0259 (the repository-wide file sequence,
-- assigned by the coordinator): a "cannot participate" answer stays on the
-- Limitations list when a later response does not answer for that person (#3497;
-- reports spec, "Limitations"). This file is installed by its Django migration in
-- the responses app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest. Reversing
-- needs its own forward migration.
--
-- The list read the Family's current response alone. That response can leave a
-- Member out (ParishSoft did not list them then) or a New Member (Staff entered them
-- in ParishSoft), and the next one, from a page that is out of date, can store a No
-- that nobody gave, naming the Member under "not_asked" (#3490). Each time open
-- work dropped off the list, the menu's count and My review work.
--
-- stewardship_limitations_given_v1 is the one rule of which answers count now: a
-- person's is the one in the latest response that answers for them. It ends when the
-- Family reports the Member moved or deceased, and a New Member's also when the
-- Family takes the person back or Staff ignore them. The Family's own answer (cannot
-- attend) stays the current response's. Two functions ask it, each its newest
-- earlier definition (0238) with only that changed:
--   - the Limitations selection, stewardship_limitations_report_v3, which _v2, the
--     menu's count, My review work, the review wizard and the files read. Each
--     person's row names the response that gives the answer, with its time, and
--     says whether the Family has sent another since. Without a name there (a
--     campaign without the census), the name is ParishSoft's as of that response if
--     ParishSoft no longer lists the Member;
--   - the guard of a decision, which had to be on the current response. It is on the
--     response that gives the answer, so Staff can decide what the list shows.
--
-- None is SECURITY DEFINER and no file gives one a REVOKE, GRANT or ALTER, so there
-- is nothing to repeat: CREATE OR REPLACE keeps the owner and grants, and each
-- statement names its fixed search_path, and the selection STABLE and JIT off,
-- again. The closing DO block compares all of them with what was recorded first. No
-- table, index, row or grant changes.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The two replaced functions' grants, settings, owner and other attributes before
-- the replacement, compared in the DO block. A transaction-local setting holds
-- them: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0259_acl', (
    SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_limitation_review_guard_v1','stewardship_limitations_report_v3')), true);

-- The "cannot" answers that count now, for the Family whose current response (its
-- effective live one, or its latest in one Testing rehearsal) is given: whose each
-- is, and the response that gives it. Reads the Family's responses by
-- submission_family_version (family_id, mode, family_version).
CREATE FUNCTION public.stewardship_limitations_given_v1(current_response uuid)
RETURNS TABLE(kind text, member_key text, submission_id uuid)
LANGUAGE sql STABLE ROWS 5 SET search_path TO pg_catalog,public,pg_temp AS $$
    SELECT 'family'::text,''::text,f.id FROM stewardship_submission f
    WHERE f.id=current_response AND f.answers->'cannot_attend'='true'::jsonb
    UNION ALL
    SELECT n.kind,n.key,n.id FROM stewardship_submission r
    CROSS JOIN LATERAL (
        -- What the Family last said about each person. A New Member and the
        -- ParishSoft Member a refresh linked them to are one person (#1670).
        SELECT DISTINCT ON (coalesce(l.member_key,a.key)) a.kind,a.key,t.id,a.unable
        FROM stewardship_submission t
        CROSS JOIN LATERAL (
            SELECT g.kind,e.key,e.value->'cannot_serve'='true'::jsonb AS unable
            FROM (VALUES ('member','members'),
                ('proposed_member','proposed_members')) g(kind,grp)
            CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(
                t.answers->'service'->g.grp)='object'
                THEN t.answers->'service'->g.grp END) e
            WHERE jsonb_typeof(e.value->'cannot_serve')='boolean'
                -- The No stored for a person the submitted page did not ask about
                -- is nobody's answer (#3490, #3495).
                AND (t.card_answers->'not_asked' OPERATOR(pg_catalog.?) e.key) IS NOT TRUE
            -- The Family's report that a Member moved or died ends the answer until
            -- a later response answers for them, also once Staff ignored the report:
            -- the same test that leaves the Member's Ministries out of the response
            -- and so withdraws their open requests. Without this SELECT, the answer
            -- would stay listed.
            UNION ALL
            SELECT 'member',m.key,false FROM jsonb_each(t.answers->'members') m
            WHERE m.value OPERATOR(pg_catalog.?|) ARRAY['moved_household','deceased_status']
        ) a
        LEFT JOIN stewardship_added_member_link l ON l.family_id=t.family_id
            AND a.kind='proposed_member' AND l.proposed_key=a.key
        WHERE t.family_id=r.family_id AND t.mode=r.mode
            AND t.family_version<=r.family_version AND t.campaign_id=r.campaign_id
            AND t.rehearsal_epoch_id IS NOT DISTINCT FROM r.rehearsal_epoch_id
        ORDER BY coalesce(l.member_key,a.key),t.family_version DESC,a.kind) n
    WHERE r.id=current_response AND n.unable
        -- A New Member the current response leaves out: Staff entered them, so the
        -- form no longer shows them, and the answer still counts; or the Family took
        -- them back, or Staff ignored them, and it does not. Their newest change says.
        AND (n.kind='member'
            OR r.answers->'proposed_members' OPERATOR(pg_catalog.?) n.key
            OR (SELECT p.decision<>'ignored' AND p.execution NOT IN ('cancelled','superseded')
                    AND coalesce(p.submitted_value,'null'::jsonb)<>'null'::jsonb
                FROM stewardship_submission c
                JOIN stewardship_proposed_change p ON p.submission_id=c.id
                    AND p.entity_kind='proposed_member' AND p.entity_key=n.key
                    AND p.field='new_member'
                WHERE c.family_id=r.family_id AND c.mode=r.mode
                    AND c.family_version<=r.family_version AND c.campaign_id=r.campaign_id
                    AND c.rehearsal_epoch_id IS NOT DISTINCT FROM r.rehearsal_epoch_id
                ORDER BY c.family_version DESC LIMIT 1))
$$;

-- A decision on a limitation: copied from its newest definition (0238).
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
       -- The response that gives the answer now: the Family's current one, or
       -- for a person perhaps an earlier one (0259).
       OR NOT EXISTS (SELECT 1 FROM public.stewardship_limitations_given_v1(effective) g
           WHERE g.submission_id=response.id AND g.kind=NEW.kind AND g.member_key=NEW.member_key)
       -- Answers that may be reviewed now (0235).
       OR NOT public.stewardship_answers_open_v1(response.rehearsal_epoch_id,
           response.campaign_id)
       OR response.family_id<>family.id
       OR response.campaign_id<>family.campaign_id
       OR NOT stewardship_export_authorized_v1(NEW.actor_id)
       OR NOT stewardship_export_admitted_v1(family.campaign_id,true)
       OR NEW.expected_version IS DISTINCT FROM decisions
       OR NEW.expected_version>=9223372036854775807 OR length(NEW.note)>2000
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

-- Limitations' rows in one answers scope: copied from its newest definition (0238).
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
    -- Each person's answer, from the response that gives it (0259), which can
    -- be an earlier one than the Family's current response.
    SELECT r.family_duid,r.family_name,s.submitted_at,g.grp,a.member_key,
        s.id AS submission_id,r.family_campaign_id,a.kind,s.id<>r.id AS earlier,
        -- The Family's own corrected name first, then the parish record.
        coalesce(nullif(btrim(concat_ws(' ',
                nullif(btrim(s.answers->g.grp->a.member_key->>'first_name'),''),
                nullif(btrim(s.answers->g.grp->a.member_key->>'last_name'),''))),''),
            nullif(btrim(concat_ws(' ',
                nullif(btrim(sm.canonical::jsonb->>'firstName'),''),
                nullif(btrim(sm.canonical::jsonb->>'lastName'),''))),''),
            'Unavailable name') AS member_name
    FROM responses r
    -- Only a Family with such an answer in any response is asked for its
    -- current ones: few have one, and every Admin page's menu runs this. One
    -- lookup per Family by its key, as above, and the next join takes its
    -- value, so the planner cannot ask every Family first.
    CROSS JOIN LATERAL (SELECT r.id AS current_response FROM stewardship_submission y
        WHERE y.family_id=r.family_campaign_id AND y.mode=answers_mode
            AND jsonb_path_exists(y.answers,'$.service.*.*.cannot_serve?(@==true)')
        LIMIT 1) c
    CROSS JOIN LATERAL public.stewardship_limitations_given_v1(c.current_response) a
    JOIN (VALUES ('member','members'),('proposed_member','proposed_members')) g(kind,grp)
        ON g.kind=a.kind
    JOIN stewardship_submission s ON s.id=a.submission_id
    CROSS JOIN selected x
    -- The parish record now, or the one the response was checked against.
    LEFT JOIN LATERAL (SELECT m.payload_id FROM stewardship_snapshot_member m
        WHERE g.grp='members' AND m.source_key=a.member_key
            AND m.snapshot_id IN (x.source_id,s.validation_source_id)
        ORDER BY m.snapshot_id=x.source_id DESC LIMIT 1) mm ON true
    LEFT JOIN stewardship_source_member sm ON sm.id=mm.payload_id
    WHERE parameters->>'show' IN ('any','cannot_serve')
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
            'earlier',q.earlier,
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

DO $check$
BEGIN
    -- Each function once, with exactly the body above (the md5), invoker's rights,
    -- its volatility and settings.
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        JOIN (VALUES
            ('stewardship_limitations_given_v1','s','d6fa243977289bed751ae2ca9741787b',
                ARRAY['search_path=pg_catalog, public, pg_temp']),
            ('stewardship_limitation_review_guard_v1','v','2d4f31d64b0442d2b1a5df4e378d04a6',
                ARRAY['search_path=pg_catalog, public, pg_temp']),
            ('stewardship_limitations_report_v3','s','50d4689b1e40e311732e461607a72837',
                ARRAY['search_path=pg_catalog, public, pg_temp','jit=off'])
        ) w(name,volatility,body,settings) ON w.name=p.proname
        WHERE n.nspname='public' AND NOT p.prosecdef AND p.provolatile::text=w.volatility
          AND md5(p.prosrc)=w.body AND p.proconfig=w.settings)<>3 THEN
        RAISE EXCEPTION 'Migration 0259: the Limitations list still leaves out an answer that counts';
    END IF;
    IF current_setting('stewardship.migration_0259_acl', true) IS DISTINCT FROM (
        SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_limitation_review_guard_v1','stewardship_limitations_report_v3')) THEN
        RAISE EXCEPTION 'Migration 0259: a replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
