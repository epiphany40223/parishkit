-- Frozen forward migration file 0282 (the repository-wide file sequence,
-- assigned by the coordinator): a refresh checks a New Member's Ministry
-- requests (#3714; review-pipeline spec, "Refresh checks"). This file is
-- installed by its Django migration in the responses app and must never change
-- once released; tests/stewardship/test_schema_migration_files.py pins its
-- digest. Reversing needs its own forward migration.
--
-- A refresh checked the decided Ministry requests of ParishSoft Members only, so
-- an entry for a New Member that was missed or mistyped was never noticed.
--
-- stewardship_new_member_ministry_held_v1 (new) says whether one snapshot shows
-- the person of a New Member's request in its Ministry, or NULL for no evidence.
-- stewardship_refresh_check_guard_v1 (0249's body) is copied whole with one
-- change: it admits a check of such a request, judged by that function. A
-- Member's request is judged exactly as before.
--
-- A check that the guard refuses fails the whole refresh, so there is no second
-- reading to drift from this one: responses/refresh_checks.py asks this function
-- too, about the same snapshot in the same transaction, and an entry it cannot
-- decide (NULL) gets no check on either side.
--
-- The release before this one writes no check for a New Member's request, which
-- the new guard admits as the old one did. No table, row, trigger, index or
-- grant changes, no stored check is rewritten, and both functions run as their
-- caller: only the source worker's login inserts a check. The file ends with a
-- DO block that refuses to commit unless both are installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The guard's owner, grants, rights and settings, compared in the DO block. A
-- transaction-local setting holds them, not a temporary table: the migration
-- login has no TEMP privilege.
SELECT set_config('stewardship.migration_0282_acl', (
    SELECT string_agg(coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
        ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_refresh_check_guard_v1'), true);

-- Whether a snapshot shows a New Member's request (its Ministry carried forward
-- when accepted, else the Family's) in the roster, read as a Member's request is.
-- NULL is no evidence: another kind of request, a person nobody can name, or one
-- who is not an active, living Member of the Family, or a Ministry that
-- ParishSoft no longer lists.
--
-- The person is found from what Staff did, never by a name. The New Member's
-- newest change in the same answers (the campaign's, live or of one rehearsal)
-- must be Entered by hand and not one that takes the person back. Then it is
--   1. the ParishSoft Member DUID typed at the mark in force (a corrected DUID is
--      a mark of its own); else
--   2. the Member a refresh linked to the person (0141), unless that is the DUID
--      typed for another New Member of the Family: the link is then mistaken, and
--      the other person's Ministries say nothing of this one.
CREATE FUNCTION public.stewardship_new_member_ministry_held_v1(
    input_snapshot uuid, input_request uuid)
    RETURNS boolean LANGUAGE sql STABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
    WITH asked AS (
        SELECT r.entity_key, s.family_id, s.campaign_id, s.mode, s.rehearsal_epoch_id,
            CASE WHEN r.state='resolved' AND r.outcome IN ('joined','leave_confirmed')
                THEN coalesce(r.reviewed_ministry_duid,r.ministry_duid)
                ELSE r.ministry_duid END AS ministry_duid
        FROM public.stewardship_ministry_request r
        JOIN public.stewardship_submission s ON s.id=r.submission_id
        WHERE r.id=input_request AND r.entity_kind='proposed_member'
    ), people AS (
        SELECT DISTINCT ON (p.entity_key) p.entity_key, p.id, p.version, p.execution, p.submitted_value
        FROM asked
        JOIN public.stewardship_submission s ON s.family_id=asked.family_id
            AND s.campaign_id=asked.campaign_id AND s.mode=asked.mode
            AND s.rehearsal_epoch_id IS NOT DISTINCT FROM asked.rehearsal_epoch_id
        JOIN public.stewardship_proposed_change p ON p.submission_id=s.id
            AND p.entity_kind='proposed_member' AND p.field='new_member'
            AND p.execution NOT IN ('cancelled','superseded')
        ORDER BY p.entity_key, s.family_version DESC
    ), entered AS (
        SELECT people.entity_key, mark.member_duid::text AS typed
        FROM people
        LEFT JOIN public.stewardship_proposal_resolution mark ON mark.proposal_id=people.id
            AND mark.expected_version=people.version-1 AND mark.action='entered'
        WHERE people.execution='resolved_external'
          AND coalesce(people.submitted_value,'null'::jsonb)<>'null'::jsonb
    )
    SELECT public.stewardship_response_ministry_held_v1(input_snapshot,asked.family_id,
        coalesce(person.typed,link.member_key),asked.ministry_duid,
        public.stewardship_ministry_roster_date_v1(asked.campaign_id,input_snapshot))
    FROM asked
    JOIN entered person ON person.entity_key=asked.entity_key
    LEFT JOIN public.stewardship_added_member_link link ON link.family_id=asked.family_id
        AND link.proposed_key=asked.entity_key
        AND NOT EXISTS (SELECT 1 FROM entered other
            WHERE other.entity_key<>asked.entity_key AND other.typed=link.member_key)
$$;

-- What a ParishSoft refresh found for an item marked entered.
-- Newest definition before this file: 0249_census_check_and_undo.sql.
CREATE OR REPLACE FUNCTION public.stewardship_refresh_check_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE
    change stewardship_proposed_change%ROWTYPE;
    request stewardship_ministry_request%ROWTYPE;
    family uuid; phase text; carried jsonb; matches boolean; roster boolean;
    marked jsonb; expected jsonb; added bigint; family_key bigint;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Refresh checks are immutable' USING ERRCODE='23514';
    END IF;
    -- Inside the promotion of the current snapshot: the owner check refresh
    -- reconciliation uses (live lease, ordered admission), and the lease's
    -- phase says whether the refresh is full. Only the source worker's
    -- login holds INSERT.
    SELECT lease.phase INTO phase FROM stewardship_source_current current_source
        JOIN stewardship_source_snapshot source ON source.id=current_source.snapshot_id
        JOIN stewardship_source_lease lease ON lease.owner_id=source.task_id
            AND lease.fence=source.source_fence
        WHERE current_source.singleton AND source.id=NEW.snapshot_id;
    IF NEW.actor_id IS NOT NULL
       OR NOT stewardship_response_source_owner_v1(NEW.snapshot_id)
       OR NEW.full_refresh IS DISTINCT FROM (phase='full')
    THEN RAISE EXCEPTION 'Refresh checks require the promoting source worker'
        USING ERRCODE='23514'; END IF;
    IF EXISTS (SELECT 1 FROM stewardship_refresh_check k
        WHERE k.outcome='confirmed' AND k.item_version=NEW.item_version
          AND (k.proposal_id=NEW.proposal_id OR k.request_id=NEW.request_id))
    THEN RAISE EXCEPTION 'A confirmed item is not checked again' USING ERRCODE='23514'; END IF;
    IF NEW.proposal_id IS NOT NULL THEN
        -- A live census change, or the open rehearsal's (#3151), Entered by hand or Updated in ParishSoft, at
        -- its current version, with the snapshot's own value for it: a
        -- Member's field, the Family's email opt-out (#1738) or home
        -- address, or a New Member by the ParishSoft Member ID recorded at
        -- its mark (#1749).
        SELECT p.* INTO change FROM stewardship_proposed_change p
            WHERE p.id=NEW.proposal_id FOR SHARE;
        SELECT s.family_id INTO family FROM stewardship_submission s
            WHERE s.id=change.submission_id
              AND public.stewardship_answers_open_v1(s.rehearsal_epoch_id,s.campaign_id);
        carried := CASE WHEN change.admin_value_set THEN change.admin_value
            ELSE change.submitted_value END;
        IF change.entity_kind='proposed_member' AND change.field='new_member' THEN
            -- The Member ID of the change's current mark: the resolution
            -- that advanced it to its current version. Confirmed once the
            -- snapshot lists that Member as an active, living Member of the
            -- Family; no ID, no check.
            SELECT r.member_duid INTO added FROM stewardship_proposal_resolution r
                WHERE r.proposal_id=change.id AND r.expected_version=change.version-1
                  AND r.action='entered';
            SELECT f.family_duid INTO family_key FROM stewardship_family_campaign f
                WHERE f.id=family;
            expected := CASE WHEN added IS NOT NULL THEN jsonb_build_object('available',true,
                'value',stewardship_member_source_status_v1(NEW.snapshot_id,added::text,family_key)
                    ='current') END;
        ELSE
            expected := stewardship_refresh_census_source_v1(
                NEW.snapshot_id,family,change.entity_kind,change.entity_key,change.field);
        END IF;
        IF change.id IS NULL OR family IS NULL
           OR change.execution NOT IN ('published','resolved_external')
           OR NOT (change.entity_kind='member'
               OR (change.entity_kind='family' AND change.field IN ('email_opt_out','home_address'))
               OR (change.entity_kind='proposed_member' AND change.field='new_member'))
           OR change.version<>NEW.item_version
           OR NEW.observed IS NULL OR NOT coalesce((NEW.observed->'available')='true'::jsonb,false)
           OR NEW.observed IS DISTINCT FROM expected
        THEN RAISE EXCEPTION 'A census refresh check requires a final change and its source value'
            USING ERRCODE='23514'; END IF;
        -- A New Member is held when the Member is listed; an address is
        -- compared without its country and ZIP+4 suffix (#1749); a removed
        -- value is an empty text or null, one value here (#3293).
        matches := CASE
            WHEN change.field='new_member' THEN NEW.observed->'value'='true'::jsonb
            WHEN change.field='home_address' THEN
                stewardship_refresh_address_key_v1(NEW.observed->'value')
                IS NOT DISTINCT FROM stewardship_refresh_address_key_v1(carried)
            ELSE stewardship_refresh_value_key_v1(change.field,NEW.observed->'value')
                IS NOT DISTINCT FROM stewardship_refresh_value_key_v1(change.field,carried) END;
        -- A yes-or-no request (moved, deceased), an opt-out whose baseline
        -- was never read, a New Member and an address whose block is not
        -- known have no third value to be wrong at. An Updated in
        -- ParishSoft change ParishSoft no longer holds is a Conflict
        -- (#1749), and only such a change is; only a full refresh says so,
        -- since a quick update's change list could lag the write. A quick
        -- update records nothing for it.
        IF NEW.outcome='ignored_now_matches' OR matches IS DISTINCT FROM (NEW.outcome='confirmed')
           OR (NEW.outcome='entered_incorrectly' AND (change.execution<>'resolved_external'
               OR change.field IN ('moved_household','deceased_status','email_opt_out',
                   'home_address','new_member')))
           OR (change.execution='published' AND NOT matches
               AND (NEW.outcome<>'conflict' OR NOT NEW.full_refresh))
           OR (NEW.outcome='conflict' AND change.execution<>'published')
        THEN RAISE EXCEPTION 'A census refresh check differs from its evidence'
            USING ERRCODE='23514'; END IF;
        -- A change a later response of the Family replaced (the same field
        -- answered again) is history and gets no check (#1737).
        IF EXISTS (SELECT 1 FROM stewardship_proposed_change later
            JOIN stewardship_submission answered ON answered.id=later.submission_id
            JOIN stewardship_submission earlier ON earlier.id=change.submission_id
            WHERE answered.family_id=earlier.family_id
              AND answered.campaign_id=earlier.campaign_id AND answered.mode=earlier.mode
              AND answered.family_version>earlier.family_version
              AND ROW(later.entity_kind,later.entity_key,later.field)
                  =ROW(change.entity_kind,change.entity_key,change.field))
        THEN RAISE EXCEPTION 'A replaced census change is not checked'
            USING ERRCODE='23514'; END IF;
        -- A change Entered by hand is judged against the value recorded at
        -- its mark (#1737): the change's stored ParishSoft value, which its
        -- first mark froze, unless the mark was made again over Entered
        -- incorrectly. A final change's version moves only by such a mark
        -- (by one), so a check at the version before the current one means
        -- the change was marked again there, and the latest such check holds
        -- the value recorded then. With no value recorded (ParishSoft could
        -- not report one at the first mark) the refresh's own value stands
        -- in, so the check may not say Entered incorrectly. A field with no
        -- third value is unchanged whenever it is not confirmed (above).
        IF change.execution='resolved_external' AND NEW.outcome<>'confirmed'
           AND change.field NOT IN ('moved_household','deceased_status','email_opt_out',
               'home_address','new_member') THEN
            SELECT k.observed INTO marked FROM stewardship_refresh_check k
                WHERE k.proposal_id=change.id AND k.item_version=change.version-1
                ORDER BY k.created_at DESC, k.id DESC LIMIT 1;
            IF marked IS NULL AND change.current_available THEN
                marked:=jsonb_build_object('available',true,'value',change.current_value);
            END IF;
            IF (marked IS NULL AND NEW.outcome='entered_incorrectly')
               OR (marked IS NOT NULL
                   AND (stewardship_refresh_value_key_v1(change.field,NEW.observed->'value')
                        IS NOT DISTINCT FROM
                        stewardship_refresh_value_key_v1(change.field,marked->'value'))
                   IS DISTINCT FROM (NEW.outcome='unchanged'))
            THEN RAISE EXCEPTION 'A census refresh check differs from the value recorded at its mark'
                USING ERRCODE='23514'; END IF;
        END IF;
    ELSE
        -- A live Ministry request, or the open rehearsal's, a person resolved or closed, at its
        -- current version, judged by the Member's roster state for the
        -- Ministry carried forward (the Edit's, else the Family's), or the
        -- Family's for an ignored request.
        SELECT r.* INTO request FROM stewardship_ministry_request r
            WHERE r.id=NEW.request_id FOR SHARE;
        SELECT s.family_id INTO family FROM stewardship_submission s
            WHERE s.id=request.submission_id
              AND public.stewardship_answers_open_v1(s.rehearsal_epoch_id,s.campaign_id);
        IF request.id IS NULL OR family IS NULL
           OR request.entity_kind NOT IN ('member','proposed_member')
           OR request.version<>NEW.item_version OR NEW.observed IS NOT NULL
           OR request.resolution_source_id IS NOT NULL
           OR request.state NOT IN ('resolved','closed_no_response')
           OR NEW.outcome IN ('entered_incorrectly','conflict')
           OR (NEW.outcome='confirmed' AND (request.state<>'resolved'
               OR request.outcome NOT IN ('joined','leave_confirmed')))
           OR (NEW.outcome='ignored_now_matches' AND request.state='resolved'
               AND request.outcome IN ('joined','leave_confirmed'))
           -- Strict phase order (#1890): an accepted request is Confirmed
           -- only after its Entered in ParishSoft tick, its latest roster
           -- entry; before it the roster showing it changes no stage.
           OR (NEW.outcome='confirmed' AND NOT coalesce((SELECT e.entered
               FROM stewardship_ministry_roster_entry e WHERE e.request_id=request.id
               ORDER BY e.sequence DESC LIMIT 1),false))
        THEN RAISE EXCEPTION 'A Ministry refresh check requires a decided request'
            USING ERRCODE='23514'; END IF;
        -- The roster as of the later of the refresh date and the campaign's
        -- commitment period start (#2293), the day staff date the request's
        -- join or leave for, until the period is under way.
        -- A New Member (#3714) has no Member key: the function finds the
        -- person, and the refresh reads its answer from the same function.
        IF request.entity_kind='member' THEN
            roster := stewardship_response_ministry_held_v1(NEW.snapshot_id,family,
                request.entity_key,CASE WHEN request.outcome IN ('joined','leave_confirmed')
                    THEN coalesce(request.reviewed_ministry_duid,request.ministry_duid)
                    ELSE request.ministry_duid END,
                stewardship_ministry_roster_date_v1((SELECT s.campaign_id
                    FROM stewardship_submission s WHERE s.id=request.submission_id),
                    NEW.snapshot_id));
        ELSE
            roster := stewardship_new_member_ministry_held_v1(NEW.snapshot_id,request.id);
        END IF;
        IF roster IS NULL
           OR (roster=(request.action='join')) IS DISTINCT FROM
              (NEW.outcome IN ('confirmed','ignored_now_matches'))
        THEN RAISE EXCEPTION 'A Ministry refresh check differs from its roster evidence'
            USING ERRCODE='23514'; END IF;
    END IF;
    -- Attribution time is database-owned.
    NEW.created_at:=statement_timestamp();
    RETURN NEW;
END $$;

-- Refuse to commit unless both functions are the ones written here (the md5s),
-- run as their caller, and the guard kept its owner, grants and settings and
-- still guards the table.
DO $check$
BEGIN
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_new_member_ministry_held_v1')<>1
       OR NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_proc guard
            ON guard.oid=to_regprocedure('public.stewardship_refresh_check_guard_v1()')
        WHERE p.oid=to_regprocedure('public.stewardship_new_member_ministry_held_v1(uuid,uuid)')
          AND NOT p.prosecdef AND p.provolatile='s' AND p.prorettype='boolean'::regtype
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND p.proacl IS NULL AND p.proowner=guard.proowner
          AND md5(p.prosrc)='d268bd14465aa60caa41fdb3d0a9dd97') THEN
        RAISE EXCEPTION 'Migration 0282: the reading of a New Member''s Ministry is not installed as written';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_trigger t ON t.tgfoid=p.oid
        WHERE p.oid=to_regprocedure('public.stewardship_refresh_check_guard_v1()')
          AND t.tgrelid='public.stewardship_refresh_check'::regclass
          AND t.tgname='stewardship_refresh_check_guard' AND t.tgenabled='O'
          AND md5(p.prosrc)='9f42f8f578ebd7d46751733f302b3bfc') THEN
        RAISE EXCEPTION 'Migration 0282: the refresh check guard is not installed as written';
    END IF;
    IF current_setting('stewardship.migration_0282_acl', true) IS DISTINCT FROM (
        SELECT string_agg(coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';')
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_refresh_check_guard_v1') THEN
        RAISE EXCEPTION 'Migration 0282: the refresh check guard lost or changed its owner, grants or settings';
    END IF;
END
$check$;
