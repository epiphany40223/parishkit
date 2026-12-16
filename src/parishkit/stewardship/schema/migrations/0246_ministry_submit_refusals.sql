-- Frozen forward migration file 0246 (the repository-wide file sequence,
-- assigned by the coordinator): a Family's submit is no longer refused over a
-- Ministry request it may change, or left as its form showed it (#3307;
-- review-pipeline spec, "Reviewed form implementation"). This file is installed
-- by its Django migration in the responses app and must never change once
-- released; tests/stewardship/test_schema_migration_files.py pins its digest and
-- checks the functions' copies here against the baseline (schema/guards.sql).
-- Reversing needs its own forward migration.
--
-- Each fault answered every Submit of that form with a server error.
--
-- stewardship_ministry_proposed_scope_v1 is rewritten. It looked for the New
-- Member's change only on the Family's previous census response, so after one
-- unchanged answer, which makes no change row, it refused to let the Family
-- withdraw that person's requests, or the application to withdraw them once
-- Staff ignored the person. For a reviewed form it now reads the form's own
-- record of the person, and no longer covers one whose Ignore was undone while
-- the form was open. A form drawn before the reviewed form is judged as before.
-- Its operators are also named in full, as new SQL must (#2166).
-- stewardship_ministry_submission_effects_v1 (0180's body) is copied whole with
-- two changes:
-- * an open request may be left as the form showed it whatever decision it
--   showed, not only when it was shown as the Family's own choice: Staff can
--   undo an Ignore or an Edit while the form is open;
-- * a choice needs no new row when it repeats an open request of a New Member
--   the form did not speak for, as a tab that kept the person can send.
--
-- No table, row, trigger, index or grant changes: both functions run as their
-- invoker. They are read only while a response is being stored, so nothing
-- already stored is judged again or needs a change.
--
-- CREATE OR REPLACE keeps the owner and grants, and neither function is
-- SECURITY DEFINER. The file ends with a DO block that refuses to commit
-- unless both are installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' owners, grants, rights and settings, compared in the
-- DO block. A transaction-local setting holds them, not a temporary table: the
-- migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0246_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
        ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN (
        'stewardship_ministry_proposed_scope_v1','stewardship_ministry_submission_effects_v1')), true);

-- Whether this response may withdraw or replace a New Member's Ministry requests
-- (review-pipeline spec, "Which requests a submit may withdraw"; #3307). Only
-- when its form spoke for the person:
-- 1. The form showed them, and the response still gives them.
-- 2. The form showed them, and the Family removed them, unless Staff have
--    entered them in ParishSoft since.
-- 3. The form left them out because Staff had ignored them, and they are still
--    ignored: nobody undid that, and the response does not send them again.
-- Otherwise it says nothing about them, and their requests stay as they are.
-- The form's own census record names the person's change, on whichever earlier
-- response it is: an unchanged answer makes no change row. Closed changes count,
-- because census derivation runs first and can already have applied this very
-- response's removal. A change that says the Family took the New Member back
-- (#3292) holds no person.
-- A form drawn before the reviewed form records none. It speaks for a New Member
-- the preceding census answer gives, with their change, unless entered.
-- The application asks this function too (responses/ministry_requests.py).
CREATE OR REPLACE FUNCTION public.stewardship_ministry_proposed_scope_v1(
    response public.stewardship_submission, identity text) RETURNS boolean
    LANGUAGE sql STABLE SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.stewardship_campaign_configuration config
        WHERE config.configuration_id=response.configuration_id AND config.record_id=response.campaign_id
          AND config.values->'modules' OPERATOR(pg_catalog.?) 'census'
    ) AND CASE WHEN response.reviewed_view THEN EXISTS (
        SELECT 1 FROM jsonb_array_elements(response.shown_items) shown
        JOIN public.stewardship_proposed_change proposal ON proposal.id::text=shown->>'item'
        JOIN public.stewardship_submission history ON history.id=proposal.submission_id
        WHERE shown->>'stream'='census'
          AND proposal.entity_kind='proposed_member' AND proposal.field='new_member'
          AND proposal.entity_key=identity AND jsonb_typeof(proposal.submitted_value)='object'
          AND history.family_id=response.family_id AND history.campaign_id=response.campaign_id
          AND history.mode=response.mode
          AND history.rehearsal_epoch_id IS NOT DISTINCT FROM response.rehearsal_epoch_id
          AND history.family_version<response.family_version
          AND CASE WHEN response.answers->'proposed_members' OPERATOR(pg_catalog.?) identity
              THEN shown->>'shown'<>'baseline'
              ELSE proposal.execution NOT IN ('published','resolved_upstream','resolved_external')
                  AND (shown->>'shown'<>'baseline' OR proposal.decision='ignored') END
    ) ELSE EXISTS (
        SELECT 1 FROM public.stewardship_submission prior
        JOIN public.stewardship_proposed_change proposal ON proposal.submission_id=prior.id
        WHERE prior.id=public.stewardship_response_census_anchor_v1(response.prior_submission_id)
          AND prior.answers->'proposed_members' OPERATOR(pg_catalog.?) identity
          AND proposal.entity_kind='proposed_member' AND proposal.field='new_member'
          AND proposal.entity_key=identity
          AND proposal.execution NOT IN ('published','resolved_upstream','resolved_external')
    ) END;
$$;

CREATE OR REPLACE FUNCTION public.stewardship_ministry_submission_effects_v1() RETURNS trigger
    LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    group_name text; entity text; member_key text; choices jsonb;
    action_name text; identifiers jsonb; identifier jsonb;
    prior public.stewardship_ministry_request;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.stewardship_submission WHERE id=NEW.id)
       OR NEW.answers->'ministries'='{}'::jsonb THEN RETURN NULL; END IF;
    FOREACH group_name IN ARRAY ARRAY['members','proposed_members'] LOOP
        entity := CASE WHEN group_name='members' THEN 'member' ELSE 'proposed_member' END;
        FOR member_key,choices IN SELECT * FROM jsonb_each(NEW.answers#>ARRAY['ministries',group_name]) LOOP
            FOR action_name,identifiers IN SELECT * FROM jsonb_each(choices) LOOP
                FOR identifier IN SELECT * FROM jsonb_array_elements(identifiers) LOOP
                    -- A choice repeating a decided request's action for the
                    -- same Member and Ministry derives nothing: the decided
                    -- request keeps its decision ("Family asked again", #1684).
                    IF NOT EXISTS (SELECT 1 FROM public.stewardship_ministry_request request
                        WHERE request.submission_id=NEW.id AND request.entity_kind=entity
                          AND request.entity_key=member_key AND request.ministry_duid=identifier::text::integer
                          AND request.action=action_name)
                       AND NOT EXISTS (SELECT 1 FROM public.stewardship_ministry_request decided
                        WHERE decided.id=public.stewardship_ministry_predecessor_v1(
                              NEW,entity,member_key,identifier::text::integer)
                          AND decided.state IN ('resolved','closed_no_response')
                          AND decided.action=action_name)
                       -- Nor does a choice repeating an open request of a New
                       -- Member the form did not speak for (#3307).
                       AND NOT (entity='proposed_member'
                        AND NOT public.stewardship_ministry_proposed_scope_v1(NEW,member_key)
                        AND EXISTS (SELECT 1 FROM public.stewardship_ministry_request untouched
                        WHERE untouched.id=public.stewardship_ministry_predecessor_v1(
                              NEW,entity,member_key,identifier::text::integer)
                          AND untouched.state IN ('new','assigned','in_progress')
                          AND untouched.action=action_name))
                       -- A response drawn as the reviewed form (#1705) left
                       -- a request it showed chosen as shown: the request,
                       -- on an earlier response of this Family and still in
                       -- force, keeps its stage and decision with no new row
                       -- (reviewed rule 1). The Ministry it showed is its own,
                       -- or the one its Edit carried forward.
                       AND NOT (NEW.reviewed_view AND EXISTS (
                        SELECT 1 FROM jsonb_array_elements(NEW.shown_items) shown
                        JOIN public.stewardship_ministry_request item ON item.id::text=shown->>'item'
                        JOIN public.stewardship_submission history ON history.id=item.submission_id
                        WHERE shown->>'stream'='ministry' AND shown->>'shown' IN ('family','reviewer')
                          AND shown->>'entity'=entity AND shown->>'key'=member_key
                          AND shown->>'action'=action_name
                          AND item.entity_kind=entity AND item.entity_key=member_key
                          AND item.action=action_name
                          AND item.state NOT IN ('cancelled','superseded')
                          AND history.family_id=NEW.family_id AND history.campaign_id=NEW.campaign_id
                          AND history.mode=NEW.mode AND history.family_version<NEW.family_version
                          AND identifier::text::integer=CASE
                              WHEN shown->>'shown'='reviewer' AND shown->>'decision' IS NOT NULL
                              THEN (SELECT edit.reviewed_ministry_duid FROM public.stewardship_ministry_revision edit
                                  WHERE edit.id::text=shown->>'decision' AND edit.request_id=item.id)
                              ELSE item.ministry_duid END)) THEN
                        RAISE EXCEPTION 'Submitted Ministry choice requires atomic derived work' USING ERRCODE='23514';
                    END IF;
                END LOOP;
            END LOOP;
        END LOOP;
    END LOOP;
    FOR prior IN SELECT DISTINCT ON (request.entity_kind,request.entity_key,request.ministry_duid) request.*
        FROM public.stewardship_ministry_request request
        JOIN public.stewardship_submission history ON history.id=request.submission_id
        JOIN public.stewardship_submission previous ON previous.id=NEW.prior_submission_id
        WHERE history.family_id=NEW.family_id AND history.campaign_id=NEW.campaign_id
          AND history.mode=NEW.mode AND history.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
          AND history.family_version<=previous.family_version
        ORDER BY request.entity_kind,request.entity_key,request.ministry_duid,history.family_version DESC
    LOOP
        IF prior.state IN ('new','assigned','in_progress')
           -- An open request the parish added is never withdrawn by the
           -- Family (reviewed rule 3): Staff sent it back to review, and
           -- it stays parish work until they decide (#2173).
           AND NOT prior.parish_added
           -- An open request left as a reviewed form (#1705) showed it stays
           -- as it is (reviewed rule 1), also when Staff undid the decision
           -- the form showed while it was open (#3307): its own Ministry
           -- chosen, the one a reviewer's Edit gave it chosen, or, for an
           -- Ignored one, its own not chosen.
           AND NOT (NEW.reviewed_view AND EXISTS (
               SELECT 1 FROM jsonb_array_elements(NEW.shown_items) shown
               CROSS JOIN LATERAL (SELECT NEW.answers#>ARRAY['ministries',
                     CASE WHEN prior.entity_kind='member' THEN 'members' ELSE 'proposed_members' END,
                     prior.entity_key,prior.action] AS chosen) answer
               WHERE shown->>'stream'='ministry' AND shown->>'item'=prior.id::text
                 AND coalesce(CASE shown->>'shown'
                     WHEN 'family' THEN answer.chosen OPERATOR(pg_catalog.@>) to_jsonb(prior.ministry_duid)
                     WHEN 'reviewer' THEN answer.chosen OPERATOR(pg_catalog.@>) (
                         SELECT to_jsonb(edit.reviewed_ministry_duid)
                         FROM public.stewardship_ministry_revision edit
                         WHERE edit.id::text=shown->>'decision' AND edit.request_id=prior.id)
                     WHEN 'baseline' THEN NOT answer.chosen OPERATOR(pg_catalog.@>) to_jsonb(prior.ministry_duid)
                     END,false)))
           AND public.stewardship_response_ministry_visible_v1(
               NEW.validation_source_id,NEW.configuration_id,NEW.campaign_id,prior.ministry_duid)
           AND ((prior.entity_kind='member' AND (NEW.answers->'members') OPERATOR(pg_catalog.?) prior.entity_key)
                OR (prior.entity_kind='proposed_member' AND
                    public.stewardship_ministry_proposed_scope_v1(NEW,prior.entity_key))) THEN
            RAISE EXCEPTION 'New informed response must reconcile earlier Ministry work' USING ERRCODE='23514';
        END IF;
    END LOOP;
    RETURN NULL;
END;
$$;

-- Refuse to commit unless both functions have their changes, the completeness
-- check is still the trigger it was, and they kept their owners, grants, rights
-- and settings.
DO $check$
BEGIN
    IF (SELECT count(*) FROM pg_proc p WHERE NOT p.prosecdef
        AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp'] AND (
        p.oid=to_regprocedure('public.stewardship_ministry_proposed_scope_v1(public.stewardship_submission,text)')
            AND p.provolatile='s'
            AND strpos(p.prosrc,'jsonb_array_elements(response.shown_items)')>0
            AND strpos(p.prosrc,'history.family_version<response.family_version')>0
            AND strpos(p.prosrc,'<>''baseline'' OR proposal.decision=''ignored''')>0
        OR p.oid=to_regprocedure('public.stewardship_ministry_submission_effects_v1()')
            AND strpos(p.prosrc,'WHEN ''baseline'' THEN NOT answer.chosen')>0
            AND strpos(p.prosrc,'stewardship_ministry_proposed_scope_v1(NEW,member_key)')>0
            AND strpos(p.prosrc,'AND NOT prior.parish_added')>0))<>2 THEN
        RAISE EXCEPTION 'Migration 0246: a Ministry check is not installed as declared';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t WHERE t.tgenabled='O'
        AND t.tgrelid='public.stewardship_submission'::regclass
        AND t.tgname='stewardship_ministry_submission_effects'
        AND t.tgdeferrable AND t.tginitdeferred
        AND t.tgfoid=to_regprocedure('public.stewardship_ministry_submission_effects_v1()')) THEN
        RAISE EXCEPTION 'Migration 0246: the completeness check is not the trigger it was';
    END IF;
    IF current_setting('stewardship.migration_0246_acl', true) IS DISTINCT FROM (
        SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';' ORDER BY p.proname)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_ministry_proposed_scope_v1','stewardship_ministry_submission_effects_v1')) THEN
        RAISE EXCEPTION 'Migration 0246: a replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
