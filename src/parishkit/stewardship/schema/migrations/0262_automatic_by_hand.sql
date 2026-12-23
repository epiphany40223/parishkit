-- Frozen forward migration file 0262 (the repository-wide file sequence,
-- assigned by the coordinator): the database admits Entered by hand for an
-- Automatic census change that is approved and pending (#3713). This file is
-- installed by its Django migration in the responses app and must never change
-- once released; tests/stewardship/test_schema_migration_files.py pins its digest.
-- Reversing needs its own forward migration.
--
-- An Automatic change (stored handling 'api') is one the ParishSoft update could
-- write. While a site keeps that update off, nobody carries such a change into
-- ParishSoft: the guard refused the mark that a person had typed it in. The guard
-- cannot see whether the update is on, which is a deployment setting, so it now
-- leaves that question to the service and holds everything else as before. The
-- service has its own refusal, so this file alone changes nothing on the site.
--
-- The function is its newest earlier definition whole (0235) with one condition
-- changed and its comment added: the refusal of an open change that is not By hand
-- names Ignore alone, no longer Entered by hand too. The condition after it, which
-- was there before, still admits Entered by hand only for a change that is
-- approved, pending and so out of conflict. An Ignore of an Automatic change is
-- refused here as before (its Ignore is a review), and so is everything else.
--
-- What the mark meets next needs no change. The census guard and the resolution's
-- effect check read its action and the refresh check's guard its result, none of
-- them the handling. The update's plan and confirmation guards refuse a change that
-- is Entered by hand or has moved to another version, so none is written over it.
--
-- It is not SECURITY DEFINER and no file gives it a REVOKE, GRANT or ALTER, so there
-- is nothing to repeat: CREATE OR REPLACE keeps the owner and grants, and the
-- statement names its fixed search_path again. The closing DO block compares all of
-- them with what was recorded first. No table, row, trigger or grant changes.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The function's grants, settings, owner and other attributes before the
-- replacement, compared in the DO block. A transaction-local setting holds them:
-- the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0262_acl', (
    SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_proposal_resolution_guard_v1'), true);

-- stewardship_proposal_resolution_guard_v1: copied whole from its newest definition (0235).
CREATE OR REPLACE FUNCTION public.stewardship_proposal_resolution_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE proposal public.stewardship_proposed_change%ROWTYPE; campaign uuid;
        by_hand boolean; open_state boolean; incorrect boolean;
        replaced boolean; again boolean; undo boolean;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Census change resolutions are immutable' USING ERRCODE='23514';
    END IF;
    SELECT * INTO proposal FROM public.stewardship_proposed_change
        WHERE id=NEW.proposal_id FOR UPDATE;
    SELECT campaign_id INTO campaign FROM public.stewardship_submission
        WHERE id=proposal.submission_id
          AND public.stewardship_answers_open_v1(rehearsal_epoch_id,campaign_id);
    by_hand:=proposal.handling<>'api' OR proposal.entity_kind='family';
    open_state:=proposal.execution IN ('pending','conflict');
    -- A change a later response of the Family replaced (the same field
    -- answered again) is history: it takes neither Entered incorrectly's
    -- fixes nor a Member ID correction.
    replaced:=EXISTS (SELECT 1 FROM public.stewardship_proposed_change later
            JOIN public.stewardship_submission answered ON answered.id=later.submission_id
            JOIN public.stewardship_submission earlier ON earlier.id=proposal.submission_id
            WHERE answered.family_id=earlier.family_id
              AND answered.campaign_id=earlier.campaign_id AND answered.mode=earlier.mode
              AND answered.family_version>earlier.family_version
              AND ROW(later.entity_kind,later.entity_key,later.field)
                  =ROW(proposal.entity_kind,proposal.entity_key,proposal.field));
    -- Entered incorrectly (#1737): a change Entered by hand whose latest
    -- refresh check, at its current version, found a third value in
    -- ParishSoft. Its two fixes are Entered by hand again ('entered') and
    -- Back to review ('reopened'), Staff's as well as an Administrator's.
    incorrect:=coalesce(proposal.execution='resolved_external',false)
        AND coalesce((SELECT k.outcome='entered_incorrectly'
            FROM public.stewardship_refresh_check k
            WHERE k.proposal_id=proposal.id AND k.item_version=proposal.version
            ORDER BY k.created_at DESC, k.id DESC LIMIT 1),false)
        AND NOT replaced;
    -- A New Member's ParishSoft Member ID corrected (#1773): a New Member
    -- Entered by hand that no refresh has confirmed at its current version,
    -- marked entered again with an ID other than the one its current mark
    -- names (the resolution that advanced it to its current version, none
    -- when the mark named no ID). Staff's as well as an Administrator's. A
    -- blank ID keeps the mark in force, so it is no correction.
    again:=coalesce(proposal.execution='resolved_external',false)
        AND NOT incorrect AND NOT replaced
        AND proposal.entity_kind='proposed_member' AND proposal.field='new_member'
        AND NEW.action='entered' AND NEW.member_duid IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM public.stewardship_refresh_check k
            WHERE k.proposal_id=proposal.id AND k.item_version=proposal.version
              AND k.outcome='confirmed')
        AND NEW.member_duid IS DISTINCT FROM (SELECT r.member_duid
            FROM public.stewardship_proposal_resolution r
            WHERE r.proposal_id=proposal.id AND r.expected_version=proposal.version-1
              AND r.action='entered');
    -- Back to review undoes a terminal step (#1840): a change Entered by
    -- hand (Entered incorrectly and Confirmed too), Updated in ParishSoft
    -- or Already in ParishSoft goes back to pending with the decision
    -- behind the step kept, which the census guard checks. Staff's as well
    -- as an Administrator's, with a note; never on a change a later
    -- response of the Family replaced, which is history. Entered
    -- incorrectly's Back to review (#1737) is now this undo.
    undo:=NEW.action='reopened' AND NOT replaced
        AND coalesce(proposal.execution IN ('resolved_external','published',
            'resolved_upstream'),false);
    IF proposal.id IS NULL OR campaign IS NULL
       -- Reopening an Ignore is the Administrator's; Entered incorrectly's
       -- Back to review is an undo, so NOT undo already holds NOT incorrect.
       OR NOT public.stewardship_export_authorized_v1(NEW.actor_id,
           (NOT undo AND NEW.action='reopened' AND NOT incorrect))
       OR NOT public.stewardship_export_admitted_v1(campaign,true)
       OR NEW.expected_version IS DISTINCT FROM proposal.version
       OR NEW.expected_version>=9223372036854775807 OR length(NEW.note)>2000
       OR proposal.handling='report-only'
       OR (incorrect AND NEW.action NOT IN ('entered','reopened'))
       -- A final change takes only Entered incorrectly's mark made again, a
       -- New Member's ID correction or the undo of its terminal step (AND
       -- binds before OR).
       OR (NOT incorrect AND NOT open_state) AND NOT again AND NOT undo
       -- An open Automatic change takes no Ignore here (its Ignore is a
       -- review). It takes Entered by hand since #3713, under the rule after
       -- this one: whether a person or the ParishSoft update carries it
       -- depends on whether that update is on, which only the service can
       -- know.
       OR (open_state AND NEW.action='ignored'
           AND (NOT by_hand OR proposal.decision='ignored'))
       -- Strict phase order (#1890, decision 2 reversed): Entered by hand
       -- follows an Accept, so only an approved change out of conflict is
       -- marked; a To review or Conflict change is accepted first.
       OR (open_state AND NEW.action='entered'
           AND (proposal.decision<>'approved' OR proposal.execution<>'pending'))
       OR (open_state AND NEW.action='reopened' AND proposal.decision<>'ignored')
       -- Undoing a terminal step (#1840) says why; undoing an Ignore
       -- takes an optional note (#1889).
       OR (undo AND NEW.note !~ '\S')
       -- A ParishSoft Member ID (#1749) names the Member Staff added for a
       -- New Member they mark entered, which the refresh then confirms by;
       -- never a Member the Family's response already listed, nor one
       -- another New Member of the Family is entered as now (the same
       -- proposed Member answered again keeps its own).
       OR (NEW.member_duid IS NOT NULL AND (NEW.action<>'entered'
           OR proposal.entity_kind<>'proposed_member' OR proposal.field<>'new_member'
           OR coalesce((SELECT (response.answers->'members') OPERATOR(pg_catalog.?) NEW.member_duid::text
               FROM public.stewardship_submission response
               WHERE response.id=proposal.submission_id),true)
           OR EXISTS (SELECT 1 FROM public.stewardship_proposal_resolution other
               JOIN public.stewardship_proposed_change added ON added.id=other.proposal_id
               JOIN public.stewardship_submission answered ON answered.id=added.submission_id
               JOIN public.stewardship_submission this_response
                   ON this_response.id=proposal.submission_id
               WHERE other.member_duid=NEW.member_duid AND other.action='entered'
                 AND other.expected_version=added.version-1
                 AND added.execution='resolved_external'
                 AND added.entity_key<>proposal.entity_key
                 AND answered.family_id=this_response.family_id
                 AND answered.campaign_id=this_response.campaign_id
                 AND answered.mode=this_response.mode
                 AND answered.rehearsal_epoch_id
                     IS NOT DISTINCT FROM this_response.rehearsal_epoch_id)))
    THEN RAISE EXCEPTION 'Census change resolution lacks current authority, version or state'
        USING ERRCODE='23514'; END IF;
    -- Attribution time is database-owned.
    NEW.created_at:=statement_timestamp();
    RETURN NEW;
END $$;

DO $check$
BEGIN
    -- One definition, whose body is exactly the one above (the md5).
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_proposal_resolution_guard_v1'
          AND NOT p.prosecdef AND p.provolatile='v'
          AND p.proconfig[1]='search_path=pg_catalog, public, pg_temp'
          AND md5(p.prosrc)='a73a455046a79a1d5c0fe596c16caf98')<>1 THEN
        RAISE EXCEPTION 'Migration 0262: the census resolution guard is not installed as declared';
    END IF;
    IF current_setting('stewardship.migration_0262_acl', true) IS DISTINCT FROM (
        SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_proposal_resolution_guard_v1') THEN
        RAISE EXCEPTION 'Migration 0262: the replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
