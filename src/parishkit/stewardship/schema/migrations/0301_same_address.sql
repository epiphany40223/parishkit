-- Frozen forward migration file 0301 (the repository-wide file sequence,
-- assigned by the coordinator): a home address typed another way is the same
-- address (#4361; review-pipeline spec, "Refresh checks"). This file is installed
-- by its Django migration in the responses app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest. Reversing
-- needs its own forward migration.
--
-- A refresh confirmed an entered home address only when ParishSoft had it in the
-- Family's own spelling, so "12 Oak St" for "12 Oak Street" or "#4" for "Apt 4"
-- stayed Not seen in ParishSoft.
--
-- Created (Python's twins are in responses/home_address.py):
--   stewardship_refresh_address_words_v1   one part of an address, each word in
--                                          its one reading (_words, SAME_WORDS)
--   stewardship_refresh_address_place_v1   an address's key by place (place_key)
--   stewardship_refresh_address_holds_v1   whether ParishSoft's address is a
--                                          change's (answer_key)
-- Replaced: stewardship_refresh_check_guard_v1, 0282's body with one change, the
-- comparison of a home address.
--
-- stewardship_refresh_address_key_v1 (0138), the exact key, stays as it is: the new
-- key is built from it, and a change that is only another spelling still compares
-- by it. The submit and the census guard use neither key and are not changed: a
-- Family's change from "St" to "Street" reaches review as before.
--
-- The guard refuses a Confirmed that the address does not bear out. It admits an
-- Unchanged where only the spelling differs, which is what the release before this
-- one writes, so a refresh by that release does not fail here.
--
-- No key is stored: a check holds ParishSoft's value and its outcome. So no table,
-- row, trigger, index or grant changes, and a change that is Not seen only for its
-- spelling is Confirmed by the next refresh, a quick update too. All four functions
-- run as their caller. The file ends with a DO block that refuses to commit unless
-- they are installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The guard's owner, grants, rights and settings, compared in the DO block. A
-- transaction-local setting holds them, not a temporary table: the migration
-- login has no TEMP privilege.
SELECT set_config('stewardship.migration_0301_acl', (
    SELECT string_agg(coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
        ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_refresh_check_guard_v1'), true);

-- One part of an address (its text as the exact key has it: composed, in one case)
-- as single-spaced words, each in its one reading, the first of its line below.
-- Python's SAME_WORDS has the same lines and says why each word is there. A period
-- goes, except between two digits, and a comma is a space, so no two numbers ever
-- become one. The spaces are the ones the exact key trims.
CREATE FUNCTION public.stewardship_refresh_address_words_v1(input_text text)
    RETURNS text LANGUAGE sql IMMUTABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT coalesce(string_agg(coalesce(same.reading,typed.word),' ' ORDER BY typed.place),'')
    FROM regexp_split_to_table(
            replace(regexp_replace(regexp_replace(input_text,
                '\.(?![0-9])','','g'),
                '(^|[^0-9])\.','\1 ','g'),
                '#',' # '),
            '[\u0009-\u000D\u001C-\u0020\u0085\u00A0\u1680\u2000-\u200A\u2028\u2029\u202F\u205F\u3000,]+')
        WITH ORDINALITY typed(word,place)
    LEFT JOIN (SELECT split_part(line,' ',1) AS reading, unnest(string_to_array(line,' ')) AS word
        FROM (VALUES
            ('st street saint'), ('ave avenue av'), ('rd road'), ('dr drive'), ('ln lane'),
            ('ct court'), ('cir circle'), ('pl place'), ('blvd boulevard'), ('ter terrace'),
            ('trl trail'), ('pkwy parkway pky'), ('hwy highway'), ('sq square'), ('rte route rt'),
            ('pt point'), ('rdg ridge'), ('hts heights'), ('xing crossing'), ('mt mount'),
            ('ft fort'), ('n north'), ('s south'), ('e east'), ('w west'), ('ne northeast'),
            ('nw northwest'), ('se southeast'), ('sw southwest'), ('unit apartment apt #')
        ) lines(line)) same ON same.word=typed.word
    WHERE typed.word<>''
$$;

-- An address's key by place: the exact key (no country, no ZIP+4 suffix) with the
-- two street lines as one text, and the words of them and of the city as read
-- above. A second line that is only a number, or a number and a letter, is an
-- apartment's. NULL for no address.
CREATE FUNCTION public.stewardship_refresh_address_place_v1(input_value jsonb)
    RETURNS text LANGUAGE sql IMMUTABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT ((exact.key-ARRAY['line1','line2'])||jsonb_build_object(
        'street',btrim(regexp_replace(
            public.stewardship_refresh_address_words_v1(exact.key->>'line1')||' '
                ||CASE WHEN second.line ~ '^[0-9]+[a-z]?$' THEN 'unit ' ELSE '' END||second.line,
            '(^| )unit( unit)+(?= |$)','\1unit','g'),' '),
        'city',public.stewardship_refresh_address_words_v1(exact.key->>'city')))::text
    FROM (SELECT public.stewardship_refresh_address_key_v1(input_value)::jsonb AS key) exact
    CROSS JOIN LATERAL (
        SELECT public.stewardship_refresh_address_words_v1(exact.key->>'line2') AS line) second
    WHERE exact.key IS NOT NULL
$$;

-- Whether ParishSoft's address is the one a change carries: by place, unless the
-- change is only another spelling of its old value. ParishSoft would then hold the
-- answer before anybody typed it, so such a change compares by the exact key. A
-- change of only the country or the ZIP+4 has no spelling to look for.
CREATE FUNCTION public.stewardship_refresh_address_holds_v1(
    observed_value jsonb, carried_value jsonb, baseline_known boolean, baseline_value jsonb)
    RETURNS boolean LANGUAGE sql IMMUTABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT CASE WHEN baseline_known
            AND public.stewardship_refresh_address_place_v1(baseline_value)
                IS NOT DISTINCT FROM public.stewardship_refresh_address_place_v1(carried_value)
            AND public.stewardship_refresh_address_key_v1(baseline_value)
                IS DISTINCT FROM public.stewardship_refresh_address_key_v1(carried_value)
        THEN public.stewardship_refresh_address_key_v1(observed_value)
            IS NOT DISTINCT FROM public.stewardship_refresh_address_key_v1(carried_value)
        ELSE public.stewardship_refresh_address_place_v1(observed_value)
            IS NOT DISTINCT FROM public.stewardship_refresh_address_place_v1(carried_value) END
$$;

-- What a ParishSoft refresh found for an item marked entered.
-- Newest definition before this file: 0282_new_member_request_checks.sql.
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
        -- compared without its country and ZIP+4 suffix (#1749), and by place,
        -- not spelling, to be confirmed (#4361); a removed
        -- value is an empty text or null, one value here (#3293).
        matches := CASE
            WHEN change.field='new_member' THEN NEW.observed->'value'='true'::jsonb
            WHEN change.field='home_address' THEN
                stewardship_refresh_address_key_v1(NEW.observed->'value')
                IS NOT DISTINCT FROM stewardship_refresh_address_key_v1(carried)
                OR (NEW.outcome='confirmed' AND stewardship_refresh_address_holds_v1(
                    NEW.observed->'value',carried,change.baseline_available,change.baseline_value))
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

-- Refuse to commit unless all four functions are the ones written here (the md5s)
-- and run as their caller, the comparison gives the right answers, and the guard
-- kept its owner, grants and settings and still guards the table.
DO $check$
BEGIN
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN ('stewardship_refresh_address_words_v1',
            'stewardship_refresh_address_place_v1','stewardship_refresh_address_holds_v1'))<>3
       OR (SELECT count(*) FROM (VALUES
            ('public.stewardship_refresh_address_words_v1(text)','text','1077ad079cb80927e1161f0a6fbd391f'),
            ('public.stewardship_refresh_address_place_v1(jsonb)','text','93196f1a9f175e762bd8897abf6d39a9'),
            ('public.stewardship_refresh_address_holds_v1(jsonb,jsonb,boolean,jsonb)','boolean','782c438471099113b535eda94f07282b'))
            declared(name,result,body)
        JOIN pg_proc p ON p.oid=to_regprocedure(declared.name)
        JOIN pg_proc guard ON guard.oid=to_regprocedure('public.stewardship_refresh_check_guard_v1()')
        WHERE NOT p.prosecdef AND p.provolatile='i' AND p.prorettype=declared.result::regtype
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND p.proacl IS NULL AND p.proowner=guard.proowner
          AND md5(p.prosrc)=declared.body)<>3 THEN
        RAISE EXCEPTION 'Migration 0301: the comparison of a home address by place is not installed as written';
    END IF;
    -- Called once each way, because a body that cannot run here, or that stands on
    -- another exact key, would otherwise first show as a failed refresh.
    IF EXISTS (SELECT 1 FROM (VALUES
            ('12 Oak St., #4','7 Pine Rd',true), ('12 Oak St., #5','7 Pine Rd',false),
            ('124 Oak St','7 Pine Rd',false), ('12 Oak St., #4','12 Oak St #4',false))
            pair(observed,old,held)
        CROSS JOIN (SELECT jsonb_build_object('line1','12 Oak Street','line2','Apt 4','city','Town',
            'region','KY','postal_code','40000','country','US') AS answer) carried
        WHERE public.stewardship_refresh_address_holds_v1(
            answer||jsonb_build_object('line1',observed,'line2',''),answer,true,
            answer||jsonb_build_object('line1',old,'line2','')) IS DISTINCT FROM held) THEN
        RAISE EXCEPTION 'Migration 0301: the comparison of a home address by place gives a wrong answer';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_trigger t ON t.tgfoid=p.oid
        WHERE p.oid=to_regprocedure('public.stewardship_refresh_check_guard_v1()')
          AND t.tgrelid='public.stewardship_refresh_check'::regclass
          AND t.tgname='stewardship_refresh_check_guard' AND t.tgenabled='O'
          AND md5(p.prosrc)='61e394141bf9f8494f751978d69c47b9') THEN
        RAISE EXCEPTION 'Migration 0301: the refresh check guard is not installed as written';
    END IF;
    IF current_setting('stewardship.migration_0301_acl', true) IS DISTINCT FROM (
        SELECT string_agg(coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';')
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname='stewardship_refresh_check_guard_v1') THEN
        RAISE EXCEPTION 'Migration 0301: the refresh check guard lost or changed its owner, grants or settings';
    END IF;
END
$check$;
