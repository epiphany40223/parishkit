-- Frozen forward migration file 0274 (the repository-wide file sequence,
-- assigned centrally): a parish's own pages in the Family form (#1063; the Family
-- page designer's spec, "Stored design"). This file is installed by its Django
-- migration in the campaigns app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and checks the
-- copies here against the baseline. Reversing needs its own forward migration.
--
-- New, a plain rule that reads no data and runs as its caller:
--
-- * stewardship_family_pages_change_v1: whether a campaign's family_pages value may
--   follow another. Python's twins are validate and keeps_ids
--   (campaigns/family_pages.py); one list of cases tests both.
--
-- Each replaced function is its last definition whole, with only this change:
--
-- * stewardship_campaign_pointer_v1 (0253): a live campaign may change
--   family_pages, and a changed value must pass the rule above, in every state. An
--   unchanged value is never checked, so no configuration valid before is refused.
-- * stewardship_content_complete_v1 (0161): a page's text may belong to an own page,
--   whose slot is own_ and its ID.
-- * stewardship_engagement_rank_v1 (0002): the step name own, which every own page
--   reports, is the second. The steps after it each rank one higher, in the same
--   order; the rank is stored nowhere.
--
-- The two checks of a step's name, family_presence_shape (Family sessions) and
-- family_engagement_furthest_shape, admit own as well. Both tables are small and
-- every row passes the wider check.
--
-- No row, table, trigger, index or grant changes. CREATE OR REPLACE keeps the owner
-- and grants, and none of these is SECURITY DEFINER. The file ends with a DO block
-- that refuses to commit unless all are installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' owners, grants, rights and settings, compared in the
-- DO block. A transaction-local setting holds them, not a temporary table: the
-- migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0274_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';' ORDER BY p.proname)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_campaign_pointer_v1',
            'stewardship_content_complete_v1',
            'stewardship_engagement_rank_v1')), true);

-- Whether a campaign's Family pages may change from ``before`` to ``after``, each
-- NULL for no value. ``after`` is the one stored form of a design: an order alone,
-- other than the built-in one, or an order with at most five own pages by ascending
-- ID and the highest ID ever given. The order names each built-in page and each own
-- page once. The highest ID never falls or goes, and a page that wasn't there gets a
-- higher one, so no ID is given twice. Each step returns before a later one could
-- miscast a malformed value. A title is as Python's: no space of any kind at its ends,
-- no control character or brace, and at least one character that is seen.
CREATE FUNCTION public.stewardship_family_pages_change_v1(before jsonb, after jsonb) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE built_in CONSTANT text[] := ARRAY['people','financial','closing','additional'];
    kept integer := 0; last integer; ids integer[] := '{}'; named text[]; keys text[];
BEGIN
    IF after IS NOT DISTINCT FROM before THEN RETURN true; END IF;
    IF before->>'last_id' ~ '^[1-9][0-9]{0,5}$' THEN kept := (before->>'last_id')::integer; END IF;
    IF after IS NULL THEN RETURN kept=0; END IF;
    IF jsonb_typeof(after)<>'object' OR jsonb_typeof(after->'order') IS DISTINCT FROM 'array' THEN
        RETURN false;
    END IF;
    SELECT array_agg(k ORDER BY k) INTO keys FROM jsonb_object_keys(after) k;
    IF keys=ARRAY['last_id','order','own'] THEN
        IF jsonb_typeof(after->'last_id')<>'number' OR after->>'last_id' !~ '^[1-9][0-9]{0,5}$'
            OR jsonb_typeof(after->'own')<>'array' THEN
            RETURN false;
        END IF;
        last := (after->>'last_id')::integer;
        IF last<kept OR jsonb_array_length(after->'own')>5 OR EXISTS (
            SELECT 1 FROM jsonb_array_elements(after->'own') e(page)
            WHERE CASE WHEN jsonb_typeof(e.page)<>'object' THEN true
                WHEN (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(e.page) k) IS DISTINCT FROM ARRAY['id','title']
                    OR jsonb_typeof(e.page->'id')<>'number' OR e.page->>'id' !~ '^[1-9][0-9]{0,5}$'
                    OR jsonb_typeof(e.page->'title')<>'string' THEN true
                ELSE char_length(e.page->>'title') NOT BETWEEN 1 AND 100
                    OR e.page->>'title' ~ '^[\u0020\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]|[\u0020\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]$|[{}\u0001-\u001f\u007f-\u009f]'
                    -- No character that is seen: only spaces, joiners, direction marks and the like.
                    OR e.page->>'title' !~ '[^\u0020\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u2800\u3164\ufe00-\ufe0f\ufeff\uffa0\U000e0000-\U000e0fff]' END) THEN
            RETURN false;
        END IF;
        SELECT coalesce(array_agg((e.page->>'id')::integer ORDER BY e.position),'{}') INTO ids
        FROM jsonb_array_elements(after->'own') WITH ORDINALITY e(page,position);
        IF ids IS DISTINCT FROM (SELECT coalesce(array_agg(DISTINCT i ORDER BY i),'{}') FROM unnest(ids) i)
            OR EXISTS (SELECT 1 FROM unnest(ids) i WHERE i>last OR (i<=kept
                AND NOT coalesce(before->'own' OPERATOR(pg_catalog.@>) jsonb_build_array(jsonb_build_object('id',i)),false))) THEN
            RETURN false;
        END IF;
    ELSIF keys<>ARRAY['order'] OR kept>0 THEN
        RETURN false;
    END IF;
    IF EXISTS (SELECT 1 FROM jsonb_array_elements(after->'order') e(page) WHERE jsonb_typeof(e.page)<>'string') THEN
        RETURN false;
    END IF;
    SELECT array_agg(e.page ORDER BY e.position) INTO named
    FROM jsonb_array_elements_text(after->'order') WITH ORDINALITY e(page,position);
    IF last IS NULL AND named=built_in THEN RETURN false; END IF;
    RETURN (SELECT array_agg(n COLLATE "C" ORDER BY n COLLATE "C") FROM unnest(named) n) IS NOT DISTINCT FROM (
        SELECT array_agg(n COLLATE "C" ORDER BY n COLLATE "C")
        FROM unnest(built_in||ARRAY(SELECT 'own_'||i FROM unnest(ids) i)) n);
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_campaign_pointer_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE target uuid; candidate stewardship_campaign_configuration%ROWTYPE;
    live_state text; live_before jsonb; live_added numeric[];
BEGIN
    PERFORM pg_advisory_xact_lock(736220,1);
    IF TG_OP='INSERT' THEN
        IF NEW.current_campaign_id IS NOT NULL THEN RAISE EXCEPTION 'Bootstrap cannot select a campaign' USING ERRCODE='23514'; END IF;
        RETURN NEW;
    END IF;
    IF NEW.active_configuration_id IS NOT DISTINCT FROM OLD.active_configuration_id THEN RETURN NEW; END IF;
    IF NEW.current_campaign_id IS DISTINCT FROM OLD.current_campaign_id THEN
        RAISE EXCEPTION 'Configuration cannot replace the current pointer' USING ERRCODE='23514';
    END IF;
    target := OLD.current_campaign_id;
    IF target IS NOT NULL AND EXISTS (
        SELECT 1 FROM stewardship_campaign_configuration c WHERE c.configuration_id=NEW.active_configuration_id
        AND NOT EXISTS (SELECT 1 FROM stewardship_campaign WHERE id=c.record_id)
    ) THEN RAISE EXCEPTION 'Current campaign prevents successor creation' USING ERRCODE='23514'; END IF;
    IF target IS NULL THEN
        IF (SELECT count(*) FROM stewardship_campaign_configuration c
            WHERE c.configuration_id=NEW.active_configuration_id AND NOT EXISTS (SELECT 1 FROM stewardship_campaign WHERE id=c.record_id)) > 1 THEN
            RAISE EXCEPTION 'Only one successor can be created' USING ERRCODE='23514';
        END IF;
        SELECT record_id INTO target FROM stewardship_campaign_configuration c
        WHERE c.configuration_id=NEW.active_configuration_id AND NOT EXISTS (SELECT 1 FROM stewardship_campaign WHERE id=c.record_id);
        IF target IS NOT NULL AND (NEW.mode<>'testing' OR NEW.restore_review_required
            OR EXISTS (SELECT 1 FROM stewardship_campaign WHERE state NOT IN ('archived','purged'))
            OR EXISTS (SELECT 1 FROM stewardship_campaign_work_gate WHERE state IN ('preparing','running'))) THEN
            RAISE EXCEPTION 'Successor creation is not admitted' USING ERRCODE='23514';
        END IF;
    END IF;
    IF EXISTS (
        SELECT 1 FROM stewardship_campaign old_campaign
        JOIN stewardship_campaign_configuration old_c ON old_c.id=old_campaign.active_configuration_id
        LEFT JOIN stewardship_campaign_configuration new_c ON new_c.record_id=old_campaign.id AND new_c.configuration_id=NEW.active_configuration_id
        WHERE new_c.id IS NULL OR (old_campaign.id IS DISTINCT FROM target AND old_c.values IS DISTINCT FROM new_c.values)
    ) THEN RAISE EXCEPTION 'Historical campaigns cannot be removed or edited' USING ERRCODE='23514'; END IF;
    IF target IS NOT NULL THEN
        SELECT * INTO candidate FROM stewardship_campaign_configuration WHERE record_id=target AND configuration_id=NEW.active_configuration_id;
        IF NOT FOUND THEN RAISE EXCEPTION 'Current campaign cannot be removed' USING ERRCODE='23514'; END IF;
        -- The Families rule (#1393) is fixed when the campaign is created:
        -- every later configuration of an existing campaign carries exactly
        -- the value its current one carries, in every state, and an absent
        -- value (the legacy rule) stays absent.
        IF EXISTS (SELECT 1 FROM stewardship_campaign c JOIN stewardship_campaign_configuration old_c ON old_c.id=c.active_configuration_id
            WHERE c.id=target AND old_c.values->'campaign_families' IS DISTINCT FROM candidate.values->'campaign_families') THEN
            RAISE EXCEPTION 'The campaign''s Families cannot be changed' USING ERRCODE='23514';
        END IF;
        -- A configuration that creates the campaign may carry a rule, which
        -- must be one canonical shape (campaigns/campaign_families.py
        -- validate): a preset, or Advanced with a registration flag, Family
        -- groups by ascending id ({id, name}; id 0 only as the no-group
        -- choice) and Member statuses in ParishSoft's order. Nested CASEs fix
        -- the evaluation order, so a malformed value is refused, not miscast.
        IF NOT EXISTS (SELECT 1 FROM stewardship_campaign WHERE id=target)
            AND candidate.values OPERATOR(pg_catalog.?) 'campaign_families'
            AND NOT coalesce(CASE WHEN jsonb_typeof(candidate.values->'campaign_families')<>'object' THEN false
                WHEN candidate.values->'campaign_families'->>'rule' IN ('active_parishioners','active_parishioners_and_staff') THEN
                    (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(candidate.values->'campaign_families') k)=ARRAY['rule']
                WHEN candidate.values->'campaign_families'->>'rule'<>'advanced'
                    OR (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(candidate.values->'campaign_families') k)
                        IS DISTINCT FROM ARRAY['family_groups','member_statuses','registered','rule']
                    OR jsonb_typeof(candidate.values->'campaign_families'->'registered')<>'boolean'
                    OR jsonb_typeof(candidate.values->'campaign_families'->'family_groups')<>'array'
                    OR jsonb_typeof(candidate.values->'campaign_families'->'member_statuses')<>'array' THEN false
                WHEN jsonb_array_length(candidate.values->'campaign_families'->'family_groups')=0
                    OR EXISTS (SELECT 1 FROM jsonb_array_elements(candidate.values->'campaign_families'->'family_groups') g(grp)
                        WHERE CASE WHEN jsonb_typeof(g.grp)<>'object' THEN true
                            WHEN (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(g.grp) k) IS DISTINCT FROM ARRAY['id','name']
                                OR jsonb_typeof(g.grp->'id')<>'number' OR g.grp->>'id'!~'^(0|[1-9][0-9]{0,9})$'
                                OR jsonb_typeof(g.grp->'name')<>'string' THEN true
                            ELSE (g.grp->>'id')::bigint>=2147483648
                                OR char_length(g.grp->>'name') NOT BETWEEN 1 AND 200
                                OR (g.grp->>'id'='0' AND g.grp->>'name'<>'(No Family Group)') END) THEN false
                ELSE coalesce((SELECT bool_and(x.id>x.previous) FROM (
                        SELECT (e.grp->>'id')::bigint AS id, lag((e.grp->>'id')::bigint) OVER (ORDER BY e.position) AS previous
                        FROM jsonb_array_elements(candidate.values->'campaign_families'->'family_groups') WITH ORDINALITY e(grp,position)) x
                        WHERE x.previous IS NOT NULL),true)
                    AND candidate.values->'campaign_families'->'member_statuses'=(
                        SELECT jsonb_agg(to_jsonb(u.status) ORDER BY u.position)
                        FROM unnest(ARRAY['Active','ActOther','Unknown']) WITH ORDINALITY u(status,position)
                        WHERE candidate.values->'campaign_families'->'member_statuses' OPERATOR(pg_catalog.@>) jsonb_build_array(u.status))
                END,false) THEN
            RAISE EXCEPTION 'Invalid campaign Families rule' USING ERRCODE='23514';
        END IF;
        -- The Ministry roles that don't count as active (#3369): role names,
        -- and null for no role given. A leader role always counts, the default
        -- ones of a campaign without a list of its own included. A CASE fixes
        -- the order, so a malformed value is refused, not miscast.
        IF candidate.values OPERATOR(pg_catalog.?) 'ministry_inactive_roles'
            AND (CASE WHEN jsonb_typeof(candidate.values->'ministry_inactive_roles')<>'array' THEN true
                ELSE EXISTS (SELECT 1 FROM jsonb_array_elements(candidate.values->'ministry_inactive_roles') inactive(role)
                    WHERE (inactive.role<>'null'::jsonb AND public.stewardship_ministry_role_key_v1(inactive.role) IS NULL)
                       OR public.stewardship_ministry_role_key_v1(inactive.role) IN (
                           SELECT public.stewardship_ministry_leader_role_key_v1(leader.name)
                           FROM jsonb_array_elements_text(
                               public.stewardship_ministry_leader_roles_v1(candidate.values)) leader(name))) END) THEN
            RAISE EXCEPTION 'A Ministry leader role must count as active' USING ERRCODE='23514';
        END IF;
        -- The Family form's pages (#1063), which a live campaign may change too: a
        -- changed value names every page once and gives no own page's ID again.
        -- An unchanged one is never checked.
        IF NOT public.stewardship_family_pages_change_v1((
                SELECT old_c.values->'family_pages' FROM stewardship_campaign c
                JOIN stewardship_campaign_configuration old_c ON old_c.id=c.active_configuration_id WHERE c.id=target),
                candidate.values->'family_pages') THEN
            RAISE EXCEPTION 'Invalid Family pages' USING ERRCODE='23514';
        END IF;
        IF NEW.restore_review_required AND EXISTS (
            SELECT 1 FROM stewardship_campaign c JOIN stewardship_campaign_configuration old_c ON old_c.id=c.active_configuration_id
            WHERE c.id=target AND old_c.values IS DISTINCT FROM candidate.values
        ) THEN RAISE EXCEPTION 'Restore review holds campaign configuration changes' USING ERRCODE='23514'; END IF;
        IF EXISTS (SELECT 1 FROM stewardship_campaign c JOIN stewardship_campaign_configuration old_c ON old_c.id=c.active_configuration_id
            WHERE c.id=target AND c.structural_locked
              AND (old_c.values - ARRAY['ministry_inactive_roles','name','year_label','content_versions','end_date','artwork','reminder_workgroup','ministry_duids','ministry_leader_roles','share_options','family_pages']) IS DISTINCT FROM (candidate.values - ARRAY['ministry_inactive_roles','name','year_label','content_versions','end_date','artwork','reminder_workgroup','ministry_duids','ministry_leader_roles','share_options','family_pages'])) THEN
            RAISE EXCEPTION 'Live structural settings are locked' USING ERRCODE='23514';
        END IF;
        -- A share option's short label (#1569) is Admin-only wording, outside
        -- the Family form and its digest, so it stays editable while the
        -- structure is locked: the share options are compared without it, in
        -- their order. Everything else about them stays fixed.
        IF EXISTS (SELECT 1 FROM stewardship_campaign c JOIN stewardship_campaign_configuration old_c ON old_c.id=c.active_configuration_id
            WHERE c.id=target AND c.structural_locked
              AND (CASE WHEN jsonb_typeof(old_c.values->'share_options')='array' THEN
                    (SELECT coalesce(jsonb_agg(CASE WHEN jsonb_typeof(e.option)='object' THEN e.option - 'short_label' ELSE e.option END ORDER BY e.position),'[]'::jsonb)
                     FROM jsonb_array_elements(old_c.values->'share_options') WITH ORDINALITY e(option,position))
                    ELSE old_c.values->'share_options' END)
                IS DISTINCT FROM
                  (CASE WHEN jsonb_typeof(candidate.values->'share_options')='array' THEN
                    (SELECT coalesce(jsonb_agg(CASE WHEN jsonb_typeof(e.option)='object' THEN e.option - 'short_label' ELSE e.option END ORDER BY e.position),'[]'::jsonb)
                     FROM jsonb_array_elements(candidate.values->'share_options') WITH ORDINALITY e(option,position))
                    ELSE candidate.values->'share_options' END)) THEN
            RAISE EXCEPTION 'Live structural settings are locked' USING ERRCODE='23514';
        END IF;
        -- The one reviewed live structural exemption (#342): an Administrator
        -- may change a locked campaign's Ministry selections while it is still
        -- open. The value must stay canonical: a strictly ascending array of
        -- whole numbers, as the YAML schema writes it. Removing is always
        -- allowed. Every added DUID must be visible now: in the promoted
        -- catalog, in a campaign with the Ministry module. Answers are never
        -- touched here.
        -- Nested CASEs fix the evaluation order, so a malformed value is
        -- refused, not miscast.
        SELECT c.state, old_c.values->'ministry_duids' INTO live_state, live_before
        FROM stewardship_campaign c JOIN stewardship_campaign_configuration old_c ON old_c.id=c.active_configuration_id
        WHERE c.id=target AND c.structural_locked
          AND old_c.values->'ministry_duids' IS DISTINCT FROM candidate.values->'ministry_duids';
        IF FOUND THEN
            IF live_state NOT IN ('scheduled','active')
                OR NOT coalesce(CASE WHEN jsonb_typeof(candidate.values->'ministry_duids')='array'
                    AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(candidate.values->'ministry_duids') e(duid)
                        WHERE jsonb_typeof(e.duid)<>'number' OR e.duid#>>'{}'!~'^[0-9]{1,19}$') THEN
                    candidate.values->'ministry_duids'=(SELECT coalesce(jsonb_agg(to_jsonb(d.duid) ORDER BY d.duid),'[]'::jsonb)
                        FROM (SELECT DISTINCT (e.duid#>>'{}')::numeric AS duid
                              FROM jsonb_array_elements(candidate.values->'ministry_duids') e(duid)) d)
                    END,false) THEN
                RAISE EXCEPTION 'Live Ministry selections can only add current Ministries to an open campaign' USING ERRCODE='23514';
            END IF;
            -- The value is now a canonical array of whole numbers.
            SELECT coalesce(array_agg((added.duid#>>'{}')::numeric),'{}') INTO live_added
            FROM jsonb_array_elements(candidate.values->'ministry_duids') added(duid)
            WHERE NOT coalesce(live_before OPERATOR(pg_catalog.@>) added.duid,false);
            IF cardinality(live_added)>0 THEN
                IF NOT coalesce(candidate.values->'modules' OPERATOR(pg_catalog.?) 'ministry',false)
                    OR EXISTS (SELECT 1 FROM unnest(live_added) d WHERE d NOT BETWEEN 1 AND 2147483647) THEN
                    RAISE EXCEPTION 'Live Ministry selections can only add current Ministries to an open campaign' USING ERRCODE='23514';
                END IF;
                -- A separate statement, reached only when a locked open campaign
                -- gains a Ministry: PostgreSQL checks EXECUTE on the definer
                -- stewardship_ministry_catalog_v1 whenever a statement naming it
                -- starts, whatever a CASE or AND would evaluate. Only the
                -- configuration installer, which holds no source grants, needs
                -- it; setup completion and other activations never get here.
                IF EXISTS (SELECT 1 FROM unnest(live_added) d
                    WHERE NOT EXISTS (SELECT 1 FROM stewardship_ministry_catalog_v1() present
                        WHERE present.ministry_duid=d::integer)) THEN
                    RAISE EXCEPTION 'Live Ministry selections can only add current Ministries to an open campaign' USING ERRCODE='23514';
                END IF;
            END IF;
        END IF;
    END IF;
    NEW.current_campaign_id := target;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_content_complete_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE records jsonb; actual jsonb;
BEGIN
    records := coalesce(NEW.canonical_document->'sections'->'content', '[]'::jsonb);
    IF NEW.validation_schema NOT IN ('campaign-content-v5', 'source-cadence-v8', 'users-v10', 'campaign-series-v11', 'campaign-series-v12') THEN
        IF records <> '[]'::jsonb THEN
            RAISE EXCEPTION 'Content requires its versioned schema'
                USING ERRCODE='23514';
        END IF;
        RETURN NULL;
    END IF;
    IF jsonb_typeof(records) IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'Invalid content shape' USING ERRCODE='23514';
    END IF;
    IF EXISTS (SELECT 1 FROM public.stewardship_content_version
        WHERE configuration_id=NEW.id AND NOT (
            (kind='page' AND slot IN ('welcome', 'login_help', 'pre_start', 'post_end',
                'census', 'member_census', 'ministry', 'financial', 'closing',
                'additional', 'review', 'thank_you', 'access_denied',
                'submission_confirmation'))
            -- One of the parish's own pages (#1063), by its ID.
            OR (kind='page' AND slot ~ '^own_[1-9][0-9]{0,5}$')
            OR (kind='email' AND slot IN ('initial', 'reminder', 'confirmation',
                'daily_digest', 'weekly_digest', 'critical_alert'))
        )) THEN
        RAISE EXCEPTION 'Invalid content slot' USING ERRCODE='23514';
    END IF;
    SELECT coalesce(jsonb_agg(jsonb_build_object('id', record_id, 'values',
        jsonb_build_object('campaign_id', campaign_id, 'kind', kind, 'slot', slot,
            'subject', subject, 'html', html, 'text', text)) ORDER BY record_id),
        '[]'::jsonb) INTO actual
    FROM public.stewardship_content_version WHERE configuration_id=NEW.id;
    IF actual IS DISTINCT FROM (
        SELECT coalesce(jsonb_agg(item ORDER BY item->>'id'), '[]'::jsonb)
        FROM jsonb_array_elements(records) item
    ) THEN
        RAISE EXCEPTION 'Content projections are incomplete' USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_engagement_rank_v1(section text) RETURNS integer
LANGUAGE sql IMMUTABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    SELECT COALESCE(array_position(ARRAY['welcome','own','census','members','ministry','financial','closing','additional','review'], section), 0)
$$;

ALTER TABLE public.stewardship_family_session DROP CONSTRAINT family_presence_shape;
ALTER TABLE public.stewardship_family_session ADD CONSTRAINT family_presence_shape CHECK ((((presence_at IS NULL) AND ((presence_section)::text = ''::text)) OR ((presence_at >= authenticated_at) AND (presence_at IS NOT NULL) AND (presence_at < expires_at) AND ((presence_section)::text = ANY ((ARRAY['welcome'::character varying, 'own'::character varying, 'census'::character varying, 'members'::character varying, 'ministry'::character varying, 'financial'::character varying, 'closing'::character varying, 'additional'::character varying, 'review'::character varying])::text[])))));
ALTER TABLE public.stewardship_family_engagement DROP CONSTRAINT family_engagement_furthest_shape;
ALTER TABLE public.stewardship_family_engagement ADD CONSTRAINT family_engagement_furthest_shape CHECK ((((furthest_at IS NULL) AND ((furthest_section)::text = ''::text)) OR ((furthest_at IS NOT NULL) AND ((furthest_section)::text = ANY ((ARRAY['welcome'::character varying, 'own'::character varying, 'census'::character varying, 'members'::character varying, 'ministry'::character varying, 'financial'::character varying, 'closing'::character varying, 'additional'::character varying, 'review'::character varying])::text[])))));

-- Refuse to commit unless everything above is installed as declared.
DO $check$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_family_pages_change_v1(jsonb,jsonb)')
          AND NOT p.prosecdef AND p.provolatile='i' AND p.proacl IS NULL
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp'])
       OR EXISTS (SELECT 1 FROM (VALUES
            (NULL::jsonb, NULL::jsonb, true),
            (NULL, '{"order":["closing","people","financial","additional"]}', true),
            (NULL, '{"order":["people","financial","closing","additional"]}', false),
            (NULL, '{"order":["own_1","people","financial","closing","additional"],"own":[{"id":1,"title":"A"}],"last_id":1}', true),
            (NULL, '{"order":["own_1","people","financial","closing","additional"],"own":[{"id":1,"title":"\u200b"}],"last_id":1}', false),
            ('{"order":["people","financial","closing","additional"],"own":[],"last_id":1}',
                '{"order":["own_1","people","financial","closing","additional"],"own":[{"id":1,"title":"A"}],"last_id":1}', false),
            ('{"order":["people","financial","closing","additional"],"own":[],"last_id":1}', NULL, false)
        ) AS wanted(before, after, allowed)
        WHERE public.stewardship_family_pages_change_v1(wanted.before, wanted.after) IS DISTINCT FROM wanted.allowed) THEN
        RAISE EXCEPTION 'Migration 0274: the rule of the Family pages is not installed as declared';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_campaign_pointer_v1()')
          AND (length(p.prosrc)-length(replace(p.prosrc,'''share_options'',''family_pages'']','')))
              =2*length('''share_options'',''family_pages'']')
          AND strpos(p.prosrc,'ARRAY[''ministry_inactive_roles'',''name'',')>0
          AND strpos(p.prosrc,'IF NOT public.stewardship_family_pages_change_v1((')>0) THEN
        RAISE EXCEPTION 'Migration 0274: the campaign pointer function is not installed as declared';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_content_complete_v1()')
          AND strpos(p.prosrc,'OR (kind=''page'' AND slot ~ ''^own_[1-9][0-9]{0,5}$'')')>0
          AND strpos(p.prosrc,'''campaign-series-v12''')>0) THEN
        RAISE EXCEPTION 'Migration 0274: the content completeness function is not installed as declared';
    END IF;
    IF public.stewardship_engagement_rank_v1('') <> 0 OR EXISTS (
        SELECT 1 FROM unnest(ARRAY['welcome','own','census','members','ministry','financial','closing','additional','review']) WITH ORDINALITY u(section,position)
        WHERE public.stewardship_engagement_rank_v1(u.section) IS DISTINCT FROM u.position::integer) THEN
        RAISE EXCEPTION 'Migration 0274: the rank of the form''s steps is not installed as declared';
    END IF;
    -- The checks, validated, exactly as PostgreSQL deparses them.
    IF (SELECT count(*) FROM pg_constraint k JOIN (VALUES
            ('public.stewardship_family_session'::regclass, 'family_presence_shape',
                'CHECK ((((presence_at IS NULL) AND ((presence_section)::text = ''''::text)) OR ((presence_at >= authenticated_at) AND (presence_at IS NOT NULL) AND (presence_at < expires_at) AND ((presence_section)::text = ANY (ARRAY[(''welcome''::character varying)::text, (''own''::character varying)::text, (''census''::character varying)::text, (''members''::character varying)::text, (''ministry''::character varying)::text, (''financial''::character varying)::text, (''closing''::character varying)::text, (''additional''::character varying)::text, (''review''::character varying)::text])))))'),
            ('public.stewardship_family_engagement'::regclass, 'family_engagement_furthest_shape',
                'CHECK ((((furthest_at IS NULL) AND ((furthest_section)::text = ''''::text)) OR ((furthest_at IS NOT NULL) AND ((furthest_section)::text = ANY (ARRAY[(''welcome''::character varying)::text, (''own''::character varying)::text, (''census''::character varying)::text, (''members''::character varying)::text, (''ministry''::character varying)::text, (''financial''::character varying)::text, (''closing''::character varying)::text, (''additional''::character varying)::text, (''review''::character varying)::text])))))')
        ) AS wanted(relation, name, definition) ON k.conrelid=wanted.relation AND k.conname=wanted.name
        WHERE k.contype='c' AND k.convalidated AND pg_get_constraintdef(k.oid)=wanted.definition)<>2 THEN
        RAISE EXCEPTION 'Migration 0274: a check of the form''s step names is not installed as declared';
    END IF;
    IF current_setting('stewardship.migration_0274_acl', true) IS DISTINCT FROM (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';' ORDER BY p.proname)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_campaign_pointer_v1',
            'stewardship_content_complete_v1',
            'stewardship_engagement_rank_v1')) THEN
        RAISE EXCEPTION 'Migration 0274: a replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
