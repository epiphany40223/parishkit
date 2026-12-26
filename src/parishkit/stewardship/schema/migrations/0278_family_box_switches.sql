-- Frozen forward migration file 0278 (the repository-wide file sequence,
-- assigned centrally): a switch for each of the Family form's three "cannot" boxes,
-- and the page of "cannot attend Mass" (#1063; the Family page designer's spec,
-- "Switches for the three boxes").
--
-- This file is installed by its Django migration in the responses app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- Functions:
--   stewardship_family_design_v1          new: whether a campaign's design of the
--     Family form may follow another. It calls the rule of its pages
--     (stewardship_family_pages_change_v1, 0274) and holds that of its boxes.
--     Python's twin is validate_boxes (campaigns/family_pages.py); one list of cases
--     tests both. It is a plain rule that reads no table
--   stewardship_campaign_pointer_v1       replaced: its text in 0274, but it asks
--     the function above, with the campaign's whole values, not the pages' rule
--   stewardship_box_answers_guard_v1      new: no response says Yes to a box that
--     is off
--   stewardship_answer_sections_guard_v1  replaced: its text in 0277 and one call,
--     of the function above, once the shape of every answer was checked
--
-- A campaign without the value family_boxes, as each one is today, may change as
-- before and takes the answers it took. While a campaign is live, the pointer guard
-- refuses a change of the value, as of every one that it doesn't name as editable.
--
-- None is SECURITY DEFINER. PUBLIC may execute the new ones by default: they only
-- answer or refuse. No table, row, trigger or grant changes, and nothing stored is
-- checked again.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' grants, settings, owners and rights, compared in the DO
-- block. A transaction-local setting holds them: the migration login has no TEMP
-- privilege.
SELECT set_config('stewardship.migration_0278_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text, ';' ORDER BY p.proname)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_campaign_pointer_v1',
            'stewardship_answer_sections_guard_v1')), true);

-- Whether a campaign's values may follow the earlier ones (NULL for a new campaign),
-- as far as the design of its Family form goes. The boxes: which are off, in sorted
-- order, and the page of "cannot attend Mass", by its text's slot. With all three on
-- and Welcome the page, there is no value. The page is one that every Family has: its
-- module or setting is on, or it is an own page that there is. A box that is itself off
-- holds no page: its own may be off or deleted, also while the campaign is live, when
-- this value can't change. The boxes are checked only when they, the pages, the modules
-- or the setting changed.
CREATE FUNCTION public.stewardship_family_design_v1(before jsonb, after jsonb) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE boxes jsonb := after->'family_boxes'; page text;
BEGIN
    IF NOT public.stewardship_family_pages_change_v1(before->'family_pages',after->'family_pages') THEN
        RETURN false;
    END IF;
    IF boxes IS NULL OR NOT EXISTS (
        SELECT 1 FROM unnest(ARRAY['family_boxes','family_pages','modules','additional_information']) k(name)
        WHERE before->k.name IS DISTINCT FROM after->k.name) THEN
        RETURN true;
    END IF;
    -- The one stored form, made from what it holds.
    IF jsonb_typeof(boxes->'attend_page') IS DISTINCT FROM 'string' OR boxes IS DISTINCT FROM jsonb_build_object(
        'attend_page',boxes->'attend_page',
        'off',(SELECT coalesce(jsonb_agg(b.name ORDER BY b.position),'[]'::jsonb)
            FROM unnest(ARRAY['cannot_attend','cannot_give','cannot_serve']) WITH ORDINALITY b(name,position)
            WHERE boxes->'off' OPERATOR(pg_catalog.@>) jsonb_build_array(b.name))) THEN
        RETURN false;
    END IF;
    page := boxes->>'attend_page';
    RETURN coalesce(CASE
        WHEN page='welcome' THEN boxes->'off'<>'[]'::jsonb
        WHEN page='closing' THEN true
        WHEN page !~ '^(own_[1-9][0-9]{0,5}|census|financial|additional)$' THEN false
        WHEN boxes->'off' OPERATOR(pg_catalog.?) 'cannot_attend' THEN true
        WHEN page ~ '^own_' THEN after->'family_pages'->'own'
            OPERATOR(pg_catalog.@>) jsonb_build_array(jsonb_build_object('id',substr(page,5)::integer))
        WHEN page='additional' THEN after->'additional_information'='true'::jsonb
        ELSE after->'modules' OPERATOR(pg_catalog.?) page END,false);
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
        -- The design of the Family form (#1063): its pages, which a live campaign may
        -- change too, and its three "cannot" boxes. A design that no change touches is
        -- never checked.
        IF NOT public.stewardship_family_design_v1((
                SELECT old_c.values FROM stewardship_campaign c
                JOIN stewardship_campaign_configuration old_c ON old_c.id=c.active_configuration_id WHERE c.id=target),
                candidate.values) THEN
            RAISE EXCEPTION 'Invalid Family form design' USING ERRCODE='23514';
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

-- A box that the campaign switched off was on no form, so no answer says Yes to it.
CREATE FUNCTION public.stewardship_box_answers_guard_v1(
    response public.stewardship_submission, campaign public.stewardship_campaign_configuration)
    RETURNS void LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    off jsonb := campaign.values->'family_boxes'->'off';
BEGIN
    IF off IS NULL THEN
        RETURN;
    END IF;
    IF (off OPERATOR(pg_catalog.?) 'cannot_attend' AND response.answers->'cannot_attend'='true'::jsonb)
       OR (off OPERATOR(pg_catalog.?) 'cannot_give' AND response.answers#>'{financial,cannot_give}'='true'::jsonb)
       OR (off OPERATOR(pg_catalog.?) 'cannot_serve' AND EXISTS (
           SELECT 1 FROM jsonb_each(response.answers->'service') people, jsonb_each(people.value) person
           WHERE person.value->'cannot_serve'='true'::jsonb)) THEN
        RAISE EXCEPTION 'Submission answers a box that is switched off' USING ERRCODE='23514';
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
        OR response.answers - ARRAY['schema','family','members','proposed_members','ministries','additional_information','financial','cannot_attend','service'] <> '{}'::jsonb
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
        WHERE n.nspname='public' AND p.proname IN ('stewardship_family_design_v1','stewardship_campaign_pointer_v1',
              'stewardship_box_answers_guard_v1','stewardship_answer_sections_guard_v1'))<>4
       OR (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND NOT p.prosecdef AND NOT p.proisstrict
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND (p.proname, pg_get_function_identity_arguments(p.oid), p.prorettype::regtype::text, p.provolatile::text, md5(p.prosrc)) IN (
            ('stewardship_family_design_v1','before jsonb, after jsonb','boolean','i','2c5eab0517e19835a8bd228d156023ae'),
            ('stewardship_campaign_pointer_v1','','trigger','v','952a6643bd28377fba906951fb65bf66'),
            ('stewardship_box_answers_guard_v1',
             'response stewardship_submission, campaign stewardship_campaign_configuration',
             'void','v','7cfec4c5da81ba871afc9bc499d49e06'),
            ('stewardship_answer_sections_guard_v1',
             'response stewardship_submission, campaign stewardship_campaign_configuration, form_session uuid',
             'void','v','58e2374b2cd3c859244996956a2bf1e7')
          ))<>4 THEN
        RAISE EXCEPTION 'Migration 0278: the four functions of the boxes are not installed as written';
    END IF;
    IF current_setting('stewardship.migration_0278_acl', true) IS DISTINCT FROM (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text, ';' ORDER BY p.proname)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_campaign_pointer_v1',
            'stewardship_answer_sections_guard_v1')) THEN
        RAISE EXCEPTION 'Migration 0278: a replaced function lost or changed its owner, grants or settings';
    END IF;
    -- Whoever applies a configuration or stores a response runs the new ones: each
    -- has the owner of the table that its trigger guards, and everyone may execute it.
    SELECT string_agg(p.proname,', ' ORDER BY p.proname) INTO wrong
      FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
      JOIN (VALUES ('stewardship_family_design_v1','public.stewardship_system_configuration'::regclass),
                   ('stewardship_box_answers_guard_v1','public.stewardship_submission'::regclass)
           ) AS guarded(name,relation) ON guarded.name=p.proname
      JOIN pg_class c ON c.oid=guarded.relation
     WHERE n.nspname='public'
       AND (p.proowner<>c.relowner OR NOT has_function_privilege('public',p.oid,'EXECUTE'));
    IF wrong IS NOT NULL THEN
        RAISE EXCEPTION 'Migration 0278: not every login may run %, or its owner is not the table''s', wrong;
    END IF;
    -- Both triggers still check every row: the configuration's on insert and update,
    -- the responses' on delete too.
    IF (SELECT count(*) FROM pg_trigger t
        WHERE t.tgenabled='O' AND t.tgqual IS NULL AND t.tgattr::text=''
          AND (t.tgrelid::regclass::text, t.tgname, t.tgtype::integer, t.tgfoid::regproc::text) IN (
            ('stewardship_system_configuration','stewardship_campaign_pointer_v1',23,'stewardship_campaign_pointer_v1'),
            ('stewardship_submission','stewardship_submission_guard',31,'stewardship_submission_guard_v1')))<>2 THEN
        RAISE EXCEPTION 'Migration 0278: a guard is not the trigger on its table';
    END IF;
END
$check$;
