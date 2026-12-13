-- Frozen forward migration file 0235 (the repository-wide file sequence,
-- assigned by the coordinator): census changes and Ministry requests can be
-- reviewed in Testing (#3151 slice 3; review pipeline spec, "Testing answers
-- on a worklist"). This file is installed by its Django migration in the
-- responses app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and
-- checks that its copies of the two guards the fresh-install baseline holds
-- (schema/guards.sql, schema/ministry_followup.sql) equal them.
--
-- The Administrator decided (2026-12-12) that in Testing staff can rehearse
-- their whole job, up to the write to ParishSoft. Every review guard admitted
-- a decision on a live answer only. Each now asks one shared predicate
-- instead, stewardship_answers_open_v1: an answer may be reviewed when it is
-- live, or when it belongs to the current active rehearsal of a draft
-- campaign, in Testing mode, with the go-live gate open. So a decision on an
-- earlier rehearsal's answer is refused, and so is one on any Testing answer
-- while go-live deletes them: nothing can be added after the cleanup's
-- inventory is sealed. Where a guard compared an answer with the Family's
-- other live ones, it compares it with those of its own mode and rehearsal,
-- so a Testing item never touches a live one, nor a live one a Testing one.
-- For a live answer every check reads what it read before.
--
-- A census change the parish added has no answer of its own.
-- stewardship_addition_rehearsal_v1 says which rehearsal it belongs to: the
-- one under way when it was added, or none (live) outside a draft or beside
-- a live response of its Family, as the go-live cleanup tells them apart.
--
-- A review wizard run is a place in a list, not a decision, so its guard
-- gains only the go-live check: starting one is refused while the gate is
-- closed, under row locks taken in the order every other writer takes them,
-- the campaign and then its credentials.
--
-- Both new functions run with their caller's rights (the web and worker
-- logins already read all four tables); none of the replaced guards is
-- SECURITY DEFINER, and CREATE OR REPLACE keeps each owner and grant. No
-- table, row, trigger, grant or credential changes, and no temporary
-- objects. The file ends with a DO block that refuses to commit unless all
-- of it is installed as declared. Reversing needs its own forward migration.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced guards' owner, grants and settings before the replacement,
-- compared in the DO block. A transaction-local setting holds them, not a
-- temporary table: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0235_acl', (
    SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
        ORDER BY p.proname),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN (
        'stewardship_proposal_review_guard_v1',
        'stewardship_proposal_resolution_guard_v1',
        'stewardship_census_addition_guard_v1',
        'stewardship_census_addition_resolution_guard_v1',
        'stewardship_ministry_request_guard_v1',
        'stewardship_ministry_revision_guard_v1',
        'stewardship_ministry_roster_entry_guard_v1',
        'stewardship_publication_field_guard_v1',
        'stewardship_refresh_check_guard_v1',
        'stewardship_review_run_guard_v1')), true);

-- Whether answers may be reviewed now, by the rehearsal they belong to: live
-- ones (no rehearsal) always, as before; a rehearsal's only while it is the
-- campaign's current active one, the campaign is a draft in Testing mode and
-- the go-live gate is open. The one copy of the rule: every guard asks it,
-- and so does Python (responses/open_answers.py). A submission's mode and
-- rehearsal always agree (its submission_mode_epoch constraint).
CREATE FUNCTION public.stewardship_answers_open_v1(answers_epoch uuid, campaign_uuid uuid)
RETURNS boolean LANGUAGE sql STABLE SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN answers_epoch IS NULL THEN true ELSE EXISTS (
        SELECT 1 FROM public.stewardship_campaign_credentials k
        JOIN public.stewardship_campaign c ON c.id=k.campaign_id
        JOIN public.stewardship_rehearsal_epoch e ON e.id=k.rehearsal_epoch_id
        CROSS JOIN public.stewardship_system_configuration r
        WHERE k.campaign_id=campaign_uuid AND k.rehearsal_epoch_id=answers_epoch
          AND NOT k.go_live_gate AND c.state='draft' AND e.state='active'
          AND r.mode='testing') END
$$;

-- The rehearsal a census change the parish added belongs to: the one under
-- way when it was added, while the campaign is a draft and the Family has no
-- live response; NULL (live) for any other. All times are the database's.
CREATE FUNCTION public.stewardship_addition_rehearsal_v1(family_uuid uuid, added_at timestamptz)
RETURNS uuid LANGUAGE sql STABLE SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT e.id FROM public.stewardship_family_campaign f
    JOIN public.stewardship_campaign c ON c.id=f.campaign_id
    JOIN public.stewardship_rehearsal_epoch e ON e.campaign_id=c.id
    WHERE f.id=family_uuid AND c.state='draft' AND e.created_at<=added_at
      AND NOT EXISTS (SELECT 1 FROM public.stewardship_submission s
          WHERE s.family_id=f.id AND s.mode='live')
      AND (e.invalidated_at IS NULL OR added_at<e.invalidated_at)
    ORDER BY e.created_at DESC LIMIT 1
$$;

-- A review of a census change (Accept, Edit, Ignore, Back to review).
-- Newest definition: 0158_ignored_note_optional.sql.
CREATE OR REPLACE FUNCTION public.stewardship_proposal_review_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE proposal public.stewardship_proposed_change%ROWTYPE; campaign uuid;
    decided boolean; edited boolean; edit_type text; edit_key text; edit_text text;
    resolved boolean;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Census change reviews are immutable' USING ERRCODE='23514';
    END IF;
    SELECT * INTO proposal FROM public.stewardship_proposed_change
        WHERE id=NEW.proposal_id FOR UPDATE;
    SELECT campaign_id INTO campaign FROM public.stewardship_submission
        WHERE id=proposal.submission_id
          AND public.stewardship_answers_open_v1(rehearsal_epoch_id,campaign_id);
    decided := NEW.decision IS DISTINCT FROM proposal.decision;
    edited := ROW(NEW.admin_value_set,NEW.admin_value)
        IS DISTINCT FROM ROW(proposal.admin_value_set,proposal.admin_value);
    resolved := NEW.accepted_base;
    IF proposal.id IS NULL OR campaign IS NULL
       -- A current Staff member or Administrator (review pipeline,
       -- decision 1); only an Administrator starts an update run.
       OR NOT public.stewardship_export_authorized_v1(NEW.actor_id,false)
       OR NOT public.stewardship_export_admitted_v1(campaign,true)
       OR NEW.expected_version IS DISTINCT FROM proposal.version
       OR NEW.expected_version>=9223372036854775807 OR length(NEW.note)>2000
       -- Every census change the worklist lists, Automatic or By hand
       -- (decision 2); report-only rows belong to other streams.
       OR proposal.handling NOT IN ('api','manual')
       -- Open only: never while queued for publication, never once final.
       OR proposal.execution NOT IN ('pending','conflict','failed')
       -- A conflict is approved only by resolving it (ADM-09.03, below).
       OR (NEW.decision='approved' AND proposal.execution='conflict' AND NOT resolved)
       -- A review records something: a decision, an edit or a resolution.
       OR NOT (decided OR edited OR resolved)
       -- A decision and an edit together only when the decision accepts:
       -- Edit is Accept with a value (review pipeline, "Reviewed stage").
       OR (decided AND edited AND NEW.decision<>'approved')
       -- A resolution ("Use the Family's value anyway", ADM-09.03; the
       -- worklist's Accept or Edit on a Conflict) accepts ParishSoft's
       -- current value, exactly as the proposal holds it and from the
       -- snapshot it came from, as the base publication merges against, and
       -- approves the change. Only on a conflict whose ParishSoft value is
       -- known.
       OR (resolved AND (proposal.execution<>'conflict'
           OR NOT proposal.current_available OR NEW.decision<>'approved'
           OR NEW.accepted_value IS DISTINCT FROM proposal.current_value
           OR NEW.accepted_source_id IS DISTINCT FROM proposal.current_source_id))
       -- Every other review accepts nothing.
       OR (NOT resolved AND ROW(NEW.accepted_value,NEW.accepted_source_id)
           IS DISTINCT FROM ROW(NULL::jsonb,NULL::uuid))
       -- Sending an ignored change back to review takes an optional
       -- note, as every decision does (#1889).
    THEN RAISE EXCEPTION 'Census change review lacks current authority, version or state'
        USING ERRCODE='23514'; END IF;
    IF edited AND NEW.admin_value_set THEN
        -- No value can be typed for a yes-or-no answer or a whole New Member:
        -- those are accepted or ignored as the Family gave them.
        IF proposal.field IN ('moved_household','deceased_status','email_opt_out','new_member')
        THEN RAISE EXCEPTION 'Census change edit is not offered for this field'
            USING ERRCODE='23514'; END IF;
        -- A phone edit is a phone record, an address edit an address of its
        -- parts, any other edit text. (The type is worked out first: an IF
        -- condition ends at its first THEN.)
        edit_type := CASE WHEN proposal.field IN ('home_phone','mobile_phone','work_phone',
                'home_address','mailing_address')
            THEN 'object' ELSE 'string' END;
        IF NEW.admin_value IS NULL OR NEW.admin_value='null'::jsonb
           OR jsonb_typeof(NEW.admin_value) IS DISTINCT FROM edit_type
           OR octet_length(NEW.admin_value::text)>1024
        THEN RAISE EXCEPTION 'Census change edit has no value of its field''s shape'
            USING ERRCODE='23514'; END IF;
        -- The comparison validates the shape (a phone record is its own
        -- display's, an address has exactly its six text parts, a date an
        -- ISO civil date) and raises on a bad one. Its key is trimmed of the
        -- full whitespace set, so a blank edit (a tab, a no-break or
        -- ideographic space) has an empty key; a phone's key is not text, so
        -- its display is read the same way, and an address is blank when its
        -- street line is.
        edit_key := public.stewardship_response_comparison_v1(proposal.field,NEW.admin_value);
        edit_text := CASE
            WHEN proposal.field IN ('home_phone','mobile_phone','work_phone')
            THEN public.stewardship_response_comparison_v1('nickname',NEW.admin_value->'display')
            WHEN proposal.field IN ('home_address','mailing_address')
            THEN edit_key::jsonb->>'line1'
            ELSE edit_key END;
        IF edit_key IS NULL OR coalesce(edit_text,'')='' OR edit_key IS NOT DISTINCT FROM
            public.stewardship_response_comparison_v1(proposal.field,proposal.submitted_value)
        THEN RAISE EXCEPTION 'Census change edit must differ from the Family''s answer'
            USING ERRCODE='23514'; END IF;
        -- An address edit meets the Family's own address rules (#1719): the
        -- same function that holds the Family's answer, so the vocabulary
        -- (countries, US regions, ZIP) has one SQL copy. It runs after the
        -- checks above so their messages stay for the shape and a blank
        -- street line; it raises 23514 for anything the Family form refuses.
        IF proposal.field IN ('home_address','mailing_address') THEN
            PERFORM public.stewardship_response_address_guard_v1(NEW.admin_value);
        END IF;
    END IF;
    -- Attribution time is database-owned.
    NEW.created_at:=statement_timestamp();
    RETURN NEW;
END $$;

-- Entered by hand, its corrections, and Back to review of a terminal step.
-- A Member ID is taken only by another New Member of the same answers scope.
-- Newest definition: 0159_strict_phase_order.sql.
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
       OR (open_state AND NEW.action IN ('entered','ignored')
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

-- A census change the parish adds (Add).
-- Newest definition: 0147_census_addition_undo.sql.
CREATE OR REPLACE FUNCTION public.stewardship_census_addition_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE family public.stewardship_family_campaign%ROWTYPE;
    replaced public.stewardship_proposed_change%ROWTYPE;
    edit_type text; edit_key text; edit_text text;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Census additions are immutable' USING ERRCODE='23514';
    END IF;
    SELECT * INTO family FROM public.stewardship_family_campaign WHERE id=NEW.family_id;
    IF family.id IS NULL
       -- A current Staff member or Administrator (review pipeline, "Role-
       -- specific actions"), in a campaign that admits changes.
       OR NOT public.stewardship_export_authorized_v1(NEW.actor_id,false)
       OR NOT public.stewardship_export_admitted_v1(family.campaign_id,true)
       -- A Family that responded: a change is added beside its answers,
       -- live ones or the open rehearsal's (#3151).
       OR NOT EXISTS (SELECT 1 FROM public.stewardship_submission s
           WHERE s.family_id=family.id AND s.campaign_id=family.campaign_id
             AND public.stewardship_answers_open_v1(s.rehearsal_epoch_id,s.campaign_id))
       OR length(NEW.note)>2000
       -- The Family's address, or a field of a Member ParishSoft's current
       -- data lists as current in that Family: the fields a value can be
       -- typed for, as the worklist's Edit takes them.
       OR NOT ((NEW.entity_kind='family' AND NEW.entity_key=family.family_duid::text
                AND NEW.field IN ('home_address','mailing_address'))
               OR (NEW.entity_kind='member' AND NEW.entity_key ~ '^[1-9][0-9]{0,9}$'
                AND NEW.field IN ('prefix','first_name','middle_name','last_name',
                    'suffix','nickname','maiden_name','birth_date','gender','email',
                    'home_phone','mobile_phone','work_phone','marital_status',
                    'language','death_date')
                AND public.stewardship_member_source_status_v1(
                    (SELECT c.snapshot_id FROM public.stewardship_source_current c
                     WHERE c.singleton),NEW.entity_key,family.family_duid)='current'))
    THEN RAISE EXCEPTION 'Census addition lacks current authority, Family or field'
        USING ERRCODE='23514'; END IF;
    -- A phone is a phone record, an address an address of its parts, any
    -- other value text, at most 1,024 bytes. (The type is worked out first:
    -- an IF condition ends at its first THEN.)
    edit_type := CASE WHEN NEW.field IN ('home_phone','mobile_phone','work_phone',
            'home_address','mailing_address')
        THEN 'object' ELSE 'string' END;
    IF NEW.value='null'::jsonb OR jsonb_typeof(NEW.value) IS DISTINCT FROM edit_type
       OR octet_length(NEW.value::text)>1024
    THEN RAISE EXCEPTION 'Census addition has no value of its field''s shape'
        USING ERRCODE='23514'; END IF;
    -- The comparison validates the shape and raises on a bad one; a blank
    -- value has an empty key (a phone's display and an address's street
    -- line are read the same way), as 0128's edit check reads one.
    edit_key := public.stewardship_response_comparison_v1(NEW.field,NEW.value);
    edit_text := CASE
        WHEN NEW.field IN ('home_phone','mobile_phone','work_phone')
        THEN public.stewardship_response_comparison_v1('nickname',NEW.value->'display')
        WHEN NEW.field IN ('home_address','mailing_address')
        THEN edit_key::jsonb->>'line1'
        ELSE edit_key END;
    IF edit_key IS NULL OR coalesce(edit_text,'')=''
    THEN RAISE EXCEPTION 'Census addition must not be blank' USING ERRCODE='23514'; END IF;
    -- Added in place of the same Family's open ignored census change.
    IF NEW.in_place_of_id IS NOT NULL THEN
        SELECT p.* INTO replaced FROM public.stewardship_proposed_change p
            JOIN public.stewardship_submission s ON s.id=p.submission_id
            WHERE p.id=NEW.in_place_of_id AND s.family_id=family.id
              AND public.stewardship_answers_open_v1(s.rehearsal_epoch_id,s.campaign_id);
        IF replaced.id IS NULL OR replaced.decision<>'ignored'
           OR replaced.handling NOT IN ('api','manual')
           OR replaced.execution NOT IN ('pending','conflict','failed')
        THEN RAISE EXCEPTION 'Census addition replaces no ignored change'
            USING ERRCODE='23514'; END IF;
    END IF;
    -- One open change per field: an open addition, or the Family's own
    -- change that is not ignored, is decided with its own icons.
    IF EXISTS (SELECT 1 FROM public.stewardship_census_addition a
           WHERE a.family_id=NEW.family_id AND a.entity_kind=NEW.entity_kind
             AND a.entity_key=NEW.entity_key AND a.field=NEW.field
             -- An ended rehearsal's addition waits for cleanup only.
             AND public.stewardship_answers_open_v1(public.stewardship_addition_rehearsal_v1(
                 a.family_id,a.created_at),family.campaign_id)
             -- Open: no later step yet, or one Back to review reopened
             -- (#1840).
             AND coalesce((SELECT r.action FROM public.stewardship_census_addition_resolution r
                 WHERE r.addition_id=a.id ORDER BY r.sequence DESC LIMIT 1),'reopened')='reopened')
       OR EXISTS (SELECT 1 FROM public.stewardship_proposed_change p
           JOIN public.stewardship_submission s ON s.id=p.submission_id
           WHERE s.family_id=NEW.family_id
             AND public.stewardship_answers_open_v1(s.rehearsal_epoch_id,s.campaign_id)
             AND p.entity_kind=NEW.entity_kind AND p.entity_key=NEW.entity_key
             AND p.field=NEW.field AND p.decision<>'ignored'
             AND p.execution IN ('pending','conflict','queued','failed'))
    THEN RAISE EXCEPTION 'Census addition duplicates an open change'
        USING ERRCODE='23514'; END IF;
    -- ParishSoft's value of the field now, from the current snapshot, as
    -- the census source reads it: the baseline a refresh re-evaluates the
    -- addition against. Database-owned, as attribution time is.
    SELECT c.snapshot_id INTO NEW.baseline_source_id
        FROM public.stewardship_source_current c WHERE c.singleton;
    NEW.baseline := CASE NEW.entity_kind
        WHEN 'family' THEN public.stewardship_response_household_source_v1(
            NEW.baseline_source_id,NEW.family_id,NEW.entity_key,NEW.field)
        ELSE public.stewardship_response_field_source_v1(
            NEW.baseline_source_id,NEW.family_id,NEW.entity_key,NEW.field) END;
    -- Attribution time is database-owned.
    NEW.created_at:=statement_timestamp();
    RETURN NEW;
END $$;

-- An addition's later steps.
-- Newest definition: 0147_census_addition_undo.sql.
CREATE OR REPLACE FUNCTION public.stewardship_census_addition_resolution_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE campaign uuid; latest public.stewardship_census_addition_resolution%ROWTYPE;
    addition public.stewardship_census_addition%ROWTYPE;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Census addition resolutions are immutable' USING ERRCODE='23514';
    END IF;
    SELECT a.* INTO addition FROM public.stewardship_census_addition a
        WHERE a.id=NEW.addition_id;
    SELECT f.campaign_id INTO campaign FROM public.stewardship_family_campaign f
        WHERE f.id=addition.family_id;
    IF campaign IS NULL
       OR NOT public.stewardship_export_authorized_v1(NEW.actor_id,false)
       OR NOT public.stewardship_export_admitted_v1(campaign,true)
       -- Never an addition of a rehearsal that ended, nor a Testing one
       -- while go-live deletes them (#3151).
       OR NOT public.stewardship_answers_open_v1(public.stewardship_addition_rehearsal_v1(
           addition.family_id,addition.created_at),campaign)
       OR length(NEW.note)>2000
    THEN RAISE EXCEPTION 'Census addition resolution lacks current authority or state'
        USING ERRCODE='23514'; END IF;
    -- Which step may follow which (#1840): an open addition (no step yet,
    -- or reopened) is entered or withdrawn; an entered one is only
    -- reopened, by Back to review, with a note; a withdrawn one is history.
    -- The next sequence, unique per addition, refuses a second step made
    -- at the same time. (No CASE here: an IF condition ends at its first
    -- THEN.)
    SELECT * INTO latest FROM public.stewardship_census_addition_resolution r
        WHERE r.addition_id=NEW.addition_id ORDER BY r.sequence DESC LIMIT 1;
    IF NEW.sequence IS DISTINCT FROM coalesce(latest.sequence,0)+1
       OR (coalesce(latest.action,'reopened')='reopened'
           AND NEW.action NOT IN ('entered','withdrawn'))
       OR (latest.action='entered' AND (NEW.action<>'reopened' OR NEW.note !~ '\S'))
       OR latest.action='withdrawn'
    THEN RAISE EXCEPTION 'Census addition step does not follow its latest step'
        USING ERRCODE='23514'; END IF;
    -- Reopening makes the addition open again, so, as a new addition is,
    -- it is refused while the same field has another open change: another
    -- open addition, or the Family's own change that is not ignored (one
    -- added or answered after this one was entered). One field never has
    -- two open changes.
    IF NEW.action='reopened' AND (
           EXISTS (SELECT 1 FROM public.stewardship_census_addition a
               WHERE a.id<>addition.id AND a.family_id=addition.family_id
                 AND a.entity_kind=addition.entity_kind
                 AND a.entity_key=addition.entity_key AND a.field=addition.field
                 AND public.stewardship_answers_open_v1(public.stewardship_addition_rehearsal_v1(
                     a.family_id,a.created_at),campaign)
                 AND coalesce((SELECT r.action FROM public.stewardship_census_addition_resolution r
                     WHERE r.addition_id=a.id ORDER BY r.sequence DESC LIMIT 1),'reopened')='reopened')
           OR EXISTS (SELECT 1 FROM public.stewardship_proposed_change p
               JOIN public.stewardship_submission s ON s.id=p.submission_id
               WHERE s.family_id=addition.family_id
                 AND public.stewardship_answers_open_v1(s.rehearsal_epoch_id,s.campaign_id)
                 AND p.entity_kind=addition.entity_kind AND p.entity_key=addition.entity_key
                 AND p.field=addition.field AND p.decision<>'ignored'
                 AND p.execution IN ('pending','conflict','queued','failed')))
    THEN RAISE EXCEPTION 'Census addition reopens over an open change of its field'
        USING ERRCODE='23514'; END IF;
    NEW.created_at:=statement_timestamp();
    RETURN NEW;
END $$;

-- Ministry requests: only its parish-added (Add) branch changes.
-- Newest definition: 0159_strict_phase_order.sql.
CREATE OR REPLACE FUNCTION public.stewardship_ministry_request_guard_v1() RETURNS trigger
    LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    response public.stewardship_submission;
    later public.stewardship_submission;
    prior public.stewardship_ministry_request;
    successor public.stewardship_ministry_request;
    replaced public.stewardship_ministry_request;
    group_name text; expected_state text; same_intent boolean;
    staff_at timestamp with time zone;
BEGIN
    IF TG_OP='DELETE' THEN
        SELECT * INTO response FROM public.stewardship_submission WHERE id=OLD.submission_id;
        IF FOUND AND public.stewardship_test_response_cleanup_v1(response.mode,response.rehearsal_epoch_id) THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION 'Ministry history deletion requires its retention owner' USING ERRCODE='23514';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
        AND locktype='advisory' AND classid=736220 AND objid=1 AND objsubid=2
        AND mode='ExclusiveLock' AND granted) THEN
        RAISE EXCEPTION 'Ministry requests require ordered admission' USING ERRCODE='23514';
    END IF;
    IF current_user='pk_stewardship_worker' THEN
        SELECT id,family_id,campaign_id INTO response.id,response.family_id,response.campaign_id
            FROM public.stewardship_submission WHERE id=NEW.submission_id;
    ELSE
        SELECT * INTO response FROM public.stewardship_submission WHERE id=NEW.submission_id;
    END IF;
    IF response.id IS NULL THEN
        RAISE EXCEPTION 'Ministry request requires its immutable response' USING ERRCODE='23514';
    END IF;
    group_name := CASE WHEN NEW.entity_kind='member' THEN 'members' ELSE 'proposed_members' END;
    IF TG_OP='INSERT' AND NEW.parish_added THEN
        -- A request the parish added (#1684): a current Staff member or
        -- Administrator, on the Family's latest response among the live ones
        -- or the open rehearsal's (#3151), in a campaign that admits edits, for a Member that response lists and a Ministry
        -- the campaign asks about, open and unworked (its Accept follows as
        -- a revision), with no current request for that Member and
        -- Ministry. It may name the same Member's ignored request it was
        -- added in place of.
        IF current_user<>'pk_stewardship_web'
           OR NOT public.stewardship_answers_open_v1(response.rehearsal_epoch_id,response.campaign_id)
           OR NOT coalesce((public.stewardship_ministry_scope_v1(NEW.actor_id)->'operational')
               ='true'::jsonb,false)
           OR NOT public.stewardship_export_admitted_v1(response.campaign_id,true)
           OR EXISTS (SELECT 1 FROM public.stewardship_submission newer
               WHERE newer.family_id=response.family_id AND newer.campaign_id=response.campaign_id
                 AND newer.mode=response.mode
                 AND newer.rehearsal_epoch_id IS NOT DISTINCT FROM response.rehearsal_epoch_id
                 AND newer.family_version>response.family_version)
           OR NEW.entity_kind<>'member' OR NOT ((response.answers->'members') OPERATOR(pg_catalog.?) NEW.entity_key)
           OR NOT EXISTS (SELECT 1 FROM public.stewardship_campaign c
               JOIN public.stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id
               WHERE c.id=response.campaign_id
                 AND cc.values->'ministry_duids' OPERATOR(pg_catalog.@>) to_jsonb(NEW.ministry_duid))
           OR EXISTS (SELECT 1 FROM public.stewardship_ministry_request current_request
               JOIN public.stewardship_submission history ON history.id=current_request.submission_id
               WHERE history.family_id=response.family_id AND history.campaign_id=response.campaign_id
                 AND history.mode=response.mode
                 AND history.rehearsal_epoch_id IS NOT DISTINCT FROM response.rehearsal_epoch_id
                 AND current_request.entity_kind=NEW.entity_kind
                 AND current_request.entity_key=NEW.entity_key
                 -- A request holds its Family's Ministry and its Edit's:
                 -- Back to review can return it to the first.
                 AND NEW.ministry_duid IN (current_request.ministry_duid,
                     current_request.reviewed_ministry_duid)
                 AND current_request.state NOT IN ('cancelled','superseded'))
           OR NEW.version<>1 OR NEW.state<>'new' OR NEW.assignee_id IS NOT NULL
           OR NEW.superseded_by_id IS NOT NULL OR NEW.outcome IS NOT NULL
           OR NEW.resolved_at IS NOT NULL OR NEW.resolution_source_id IS NOT NULL
           OR NEW.reviewed_ministry_duid IS NOT NULL THEN
            RAISE EXCEPTION 'A request the parish adds needs Staff, a current response and a free Ministry'
                USING ERRCODE='23514';
        END IF;
        IF NEW.added_in_place_of_id IS NOT NULL THEN
            SELECT r.* INTO replaced FROM public.stewardship_ministry_request r
                JOIN public.stewardship_submission history ON history.id=r.submission_id
                WHERE r.id=NEW.added_in_place_of_id AND history.family_id=response.family_id
                  AND history.campaign_id=response.campaign_id AND history.mode=response.mode
                  AND history.rehearsal_epoch_id IS NOT DISTINCT FROM response.rehearsal_epoch_id;
            IF replaced.id IS NULL OR replaced.entity_kind<>NEW.entity_kind
               OR replaced.entity_key<>NEW.entity_key
               OR NOT (replaced.state='closed_no_response'
                   OR (replaced.state='resolved' AND replaced.outcome NOT IN ('joined','leave_confirmed'))) THEN
                RAISE EXCEPTION 'An added request replaces only the same Member''s ignored request'
                    USING ERRCODE='23514';
            END IF;
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP='INSERT' THEN
        IF NOT EXISTS (SELECT 1 FROM public.stewardship_family_form_baseline
                       WHERE id=response.baseline_id AND state='open')
           OR NEW.actor_id IS DISTINCT FROM response.family_id OR NEW.version<>1
           OR NOT coalesce(response.answers#>ARRAY['ministries',group_name,NEW.entity_key,NEW.action]
                           OPERATOR(pg_catalog.@>) to_jsonb(NEW.ministry_duid),false)
           OR NEW.superseded_by_id IS NOT NULL OR NEW.outcome IS NOT NULL
           OR NEW.resolved_at IS NOT NULL OR NEW.resolution_source_id IS NOT NULL
           OR NEW.reviewed_ministry_duid IS NOT NULL OR NEW.added_in_place_of_id IS NOT NULL THEN
            RAISE EXCEPTION 'Ministry request must derive from an in-flight final answer' USING ERRCODE='23514';
        END IF;
        SELECT * INTO prior FROM public.stewardship_ministry_request WHERE id=
            public.stewardship_ministry_predecessor_v1(response,NEW.entity_kind,NEW.entity_key,NEW.ministry_duid);
        -- A Family cannot assign Staff work, and resubmitting the same intent
        -- must not discard it: the successor inherits state and assignee only.
        same_intent := coalesce(prior.state IN ('new','assigned','in_progress')
            AND prior.action=NEW.action,false);
        expected_state := CASE WHEN same_intent THEN prior.state ELSE 'new' END;
        IF NEW.state IS DISTINCT FROM expected_state OR NEW.assignee_id IS DISTINCT FROM
            (CASE WHEN same_intent THEN prior.assignee_id END) THEN
            RAISE EXCEPTION 'Ministry request must preserve same-intent workflow state' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    -- A closed request changes only by Staff follow-up sending it back to
    -- review (or withdrawing one the parish added); its revision guard
    -- proves which (#1684). The Edit's Ministry is part of the projection.
    -- Back to review of a terminal step (Entered in ParishSoft or a
    -- Confirmed refresh check, #1840) keeps the decision: the request stays
    -- resolved with its outcome and Edit, and only its version moves.
    -- A Family response drawn as the reviewed form (#1705) may also replace
    -- or withdraw a decided request it showed (reviewed rules 2 and 3); the
    -- Family branch below checks that response.
    IF (OLD.state NOT IN ('new','assigned','in_progress')
        AND NOT (current_user='pk_stewardship_web'
            AND OLD.state IN ('resolved','closed_no_response')
            AND (NEW.state='in_progress' OR (NEW.state='cancelled' AND OLD.parish_added)
                OR (OLD.state='resolved' AND NEW.state='resolved'
                    AND NEW.outcome IS NOT DISTINCT FROM OLD.outcome
                    AND NEW.reviewed_ministry_duid IS NOT DISTINCT FROM OLD.reviewed_ministry_duid)))
        -- Only the web login (the Family branch below checks its response)
        -- or a login that is no runtime login at all (the schema owner).
        AND NOT ((current_user='pk_stewardship_web'
                  OR current_user NOT LIKE 'pk\_stewardship\_%')
            AND OLD.state IN ('resolved','closed_no_response')
            AND NEW.state IN ('superseded','cancelled') AND NOT OLD.parish_added))
       OR NEW.version<>OLD.version+1
       OR (to_jsonb(NEW)-ARRAY['state','outcome','resolved_at','resolution_source_id','superseded_by_id','assignee_id','reviewed_ministry_duid','version','updated_at'])
          IS DISTINCT FROM
          (to_jsonb(OLD)-ARRAY['state','outcome','resolved_at','resolution_source_id','superseded_by_id','assignee_id','reviewed_ministry_duid','version','updated_at']) THEN
        RAISE EXCEPTION 'Ministry provenance and closed outcomes are immutable' USING ERRCODE='23514';
    END IF;
    IF current_user='pk_stewardship_worker' THEN
        -- Strict phase order (#1890): a refresh no longer resolves an open
        -- request whose roster already shows it (the worker's only change
        -- here was that resolution). The request keeps its stage and is
        -- decided, ticked and then confirmed by a refresh check. Requests a
        -- refresh resolved before keep their resolution source as history.
        RAISE EXCEPTION 'A refresh does not resolve a Ministry request' USING ERRCODE='23514';
    ELSIF current_user='pk_stewardship_web' AND (NEW.state NOT IN ('superseded','cancelled')
        OR (NEW.state='cancelled' AND OLD.parish_added AND OLD.state='resolved')) THEN
        -- Staff follow-up. Its revision guard already proved current authority,
        -- Ministry scope, the work gate and this exact version; accept only the
        -- projection that history records. Roster evidence stays worker-owned.
        SELECT r.created_at INTO staff_at FROM public.stewardship_ministry_revision r
            WHERE r.request_id=NEW.id AND r.expected_version=OLD.version AND r.state=NEW.state
              AND r.outcome IS NOT DISTINCT FROM NEW.outcome
              AND r.assignee_id IS NOT DISTINCT FROM NEW.assignee_id
              AND r.reviewed_ministry_duid IS NOT DISTINCT FROM NEW.reviewed_ministry_duid;
        -- Staff follow-up never carries a refresh's resolution: Back to
        -- review of a request the refresh resolved, which its revision
        -- guard admits only with a note, clears it (#1840); the web login
        -- has no privilege on the column.
        NEW.resolution_source_id := NULL;
        IF NOT FOUND OR NEW.superseded_by_id IS NOT NULL THEN
            RAISE EXCEPTION 'Ministry follow-up projection requires its paired history' USING ERRCODE='23514';
        END IF;
        -- An undone terminal step keeps the decision's time (#1840).
        NEW.resolved_at := CASE WHEN OLD.state='resolved' AND NEW.state='resolved'
            THEN OLD.resolved_at WHEN NEW.outcome IS NOT NULL THEN staff_at END;
    ELSIF current_user='pk_stewardship_web' THEN
        SELECT candidate.* INTO later FROM public.stewardship_submission candidate
        JOIN public.stewardship_family_form_baseline baseline ON baseline.id=candidate.baseline_id
        WHERE baseline.state='open' AND candidate.family_id=response.family_id
          AND candidate.campaign_id=response.campaign_id AND candidate.mode=response.mode
          AND candidate.rehearsal_epoch_id IS NOT DISTINCT FROM response.rehearsal_epoch_id
          AND candidate.family_version>response.family_version
          AND OLD.id=public.stewardship_ministry_predecessor_v1(
              candidate,OLD.entity_kind,OLD.entity_key,OLD.ministry_duid);
        -- A decided request is replaced or withdrawn only by a response
        -- drawn as the reviewed form that showed it (#1705): never one the
        -- parish added, a refresh resolved or Staff ticked Entered in
        -- ParishSoft, and its outcome is cleared as the table requires.
        IF NOT FOUND OR NEW.assignee_id IS DISTINCT FROM OLD.assignee_id
           OR (OLD.state NOT IN ('new','assigned','in_progress')
               AND NOT (OLD.state IN ('resolved','closed_no_response')
                   AND later.reviewed_view AND NOT OLD.parish_added
                   AND OLD.resolution_source_id IS NULL
                   AND EXISTS (SELECT 1 FROM jsonb_array_elements(later.shown_items) shown
                       WHERE shown->>'stream'='ministry' AND shown->>'item'=OLD.id::text)
                   AND coalesce((SELECT tick.entered FROM public.stewardship_ministry_roster_entry tick
                       WHERE tick.request_id=OLD.id ORDER BY tick.sequence DESC LIMIT 1),false)=false))
           OR NEW.reviewed_ministry_duid IS NOT NULL
           OR NOT public.stewardship_response_ministry_visible_v1(
               later.validation_source_id,later.configuration_id,later.campaign_id,NEW.ministry_duid)
           OR (NEW.entity_kind='member' AND NOT ((later.answers->'members') OPERATOR(pg_catalog.?) NEW.entity_key))
           OR (NEW.entity_kind='proposed_member' AND NOT
               public.stewardship_ministry_proposed_scope_v1(later,NEW.entity_key)) THEN
            RAISE EXCEPTION 'Ministry replacement requires an informed new final response' USING ERRCODE='23514';
        END IF;
        IF NEW.state='superseded' THEN
            SELECT * INTO successor FROM public.stewardship_ministry_request WHERE id=NEW.superseded_by_id;
            IF NOT FOUND OR successor.submission_id<>later.id
               OR ROW(successor.entity_kind,successor.entity_key,successor.ministry_duid)
                  IS DISTINCT FROM ROW(NEW.entity_kind,NEW.entity_key,NEW.ministry_duid) THEN
                RAISE EXCEPTION 'Ministry successor must have the exact new response identity' USING ERRCODE='23514';
            END IF;
        ELSIF coalesce(later.answers#>ARRAY['ministries',group_name,NEW.entity_key,'join'] OPERATOR(pg_catalog.@>) to_jsonb(NEW.ministry_duid),false)
           OR coalesce(later.answers#>ARRAY['ministries',group_name,NEW.entity_key,'leave'] OPERATOR(pg_catalog.@>) to_jsonb(NEW.ministry_duid),false) THEN
            RAISE EXCEPTION 'Selected Ministry intent cannot be cancelled' USING ERRCODE='23514';
        END IF;
        -- A decided request the Family replaced or withdrew keeps no outcome
        -- (#1705); its revisions keep the decision's history.
        IF NEW.outcome IS NOT NULL THEN
            RAISE EXCEPTION 'A replaced Ministry request keeps no outcome' USING ERRCODE='23514';
        END IF;
    END IF;
    IF NEW.state IN ('superseded','cancelled') THEN
        NEW.resolved_at := NULL;
    END IF;
    NEW.updated_at := clock_timestamp();
    RETURN NEW;
END;
$$;

-- A Ministry request's decision or follow-up.
-- Newest definition: 0180_added_undo_to_review.sql.
CREATE OR REPLACE FUNCTION public.stewardship_ministry_revision_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE target stewardship_ministry_request%ROWTYPE; campaign uuid; asked jsonb;
    reopen boolean; ticked boolean; undo boolean; confirmed boolean; operational boolean;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Ministry follow-up history is immutable' USING ERRCODE='23514';
    END IF;
    PERFORM pg_advisory_xact_lock(736220,1);
    SELECT * INTO target FROM stewardship_ministry_request WHERE id=NEW.request_id FOR UPDATE;
    SELECT campaign_id INTO campaign FROM stewardship_submission
        WHERE id=target.submission_id
          AND public.stewardship_answers_open_v1(rehearsal_epoch_id,campaign_id);
    -- Cancelled and superseded requests are immutable, and a successor
    -- created by the Family invalidates every form bound to this request. A
    -- resolved or closed request changes only by going back to review,
    -- below; one the parish added too, never withdrawn (#2173).
    reopen := target.state IN ('resolved','closed_no_response');
    -- Authority follows the request's current Ministry: the one an Edit
    -- carried forward, once edited (#1684).
    IF target.id IS NULL OR campaign IS NULL
       OR (target.state NOT IN ('new','assigned','in_progress') AND NOT reopen)
       OR NOT stewardship_ministry_followup_authorized_v1(NEW.actor_id,
           coalesce(target.reviewed_ministry_duid,target.ministry_duid))
       OR NOT stewardship_export_admitted_v1(campaign,true)
       OR NEW.expected_version IS DISTINCT FROM target.version
       OR NEW.expected_version>=9223372036854775807
       OR length(NEW.notes)>5000 OR length(NEW.contact_notes)>2000
       OR length(NEW.decision_note)>2000
    THEN RAISE EXCEPTION 'Ministry follow-up change lacks current authority/version'
        USING ERRCODE='23514'; END IF;
    -- Attribution time is database-owned, so a contact cannot postdate its record.
    NEW.created_at:=statement_timestamp();
    SELECT cc.values->'ministry_duids' INTO asked FROM stewardship_campaign c
        JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id
        WHERE c.id=campaign;
    SELECT e.entered INTO ticked FROM stewardship_ministry_roster_entry e
        WHERE e.request_id=target.id ORDER BY e.sequence DESC LIMIT 1;
    -- Back to review of a terminal step (#1840): a resolved request kept
    -- resolved, with its outcome and Edit, undoes Entered in ParishSoft or
    -- a Confirmed refresh check at its version; a Staff member or
    -- Administrator only (never a Ministry leader), with a note.
    undo := reopen AND NEW.state='resolved';
    confirmed := EXISTS (SELECT 1 FROM stewardship_refresh_check k
        WHERE k.request_id=target.id AND k.item_version=target.version
          AND k.outcome='confirmed');
    operational := coalesce((stewardship_ministry_scope_v1(NEW.actor_id)->'operational')
        ='true'::jsonb,false);
    IF (NEW.assignee_id IS NOT NULL AND NOT
            stewardship_ministry_followup_authorized_v1(NEW.assignee_id,target.ministry_duid))
       OR (NEW.outcome='joined' AND target.action<>'join')
       OR (NEW.outcome='leave_confirmed' AND target.action<>'leave')
       OR NEW.contact_at>NEW.created_at
       -- Back to review: In progress with nothing carried forward, never
       -- while Staff ticked it Entered in ParishSoft or a refresh check
       -- Confirmed a person's decision (that step is undone first, by the
       -- undo below, keeping the decision), with an optional note when
       -- it reopens an ignored request (#1889), and by Staff with a note
       -- when it undoes a refresh's resolution (#1840). A request the
       -- parish added goes back to In progress too: Ignore, not Back to
       -- review, is how Staff drop one (#2173).
       OR (reopen AND NOT undo
           AND (NEW.state<>'in_progress'
           OR NEW.outcome IS NOT NULL OR NEW.reviewed_ministry_duid IS NOT NULL
           OR NEW.contact_channel IS NOT NULL OR coalesce(ticked,false)
           OR (confirmed AND target.resolution_source_id IS NULL)
           OR (target.resolution_source_id IS NOT NULL
               AND (NEW.decision_note !~ '\S' OR NOT operational))))
       -- The undo of Entered in ParishSoft or Confirmed (above): the
       -- decision as it stands, a person's (no refresh resolution), and a
       -- tick or a Confirmed check to undo.
       OR (undo AND (target.state<>'resolved'
           OR target.outcome NOT IN ('joined','leave_confirmed')
           OR NEW.outcome IS DISTINCT FROM target.outcome
           OR NEW.reviewed_ministry_duid IS DISTINCT FROM target.reviewed_ministry_duid
           OR NEW.contact_channel IS NOT NULL
           OR target.resolution_source_id IS NOT NULL
           OR NOT (coalesce(ticked,false) OR confirmed)
           OR NEW.decision_note !~ '\S' OR NOT operational))
       OR (NOT reopen AND NEW.state='cancelled')
       -- Edit: Accept with another of the campaign's Ministries carried
       -- forward, which the actor may also follow up (a leader edits only
       -- into a Ministry they lead).
       -- (The undo keeps the Edit it had, checked above.)
       OR (NEW.reviewed_ministry_duid IS NOT NULL AND NOT undo AND (NEW.state<>'resolved'
           OR NEW.outcome IS DISTINCT FROM
               CASE WHEN target.action='join' THEN 'joined' ELSE 'leave_confirmed' END
           OR NEW.reviewed_ministry_duid=target.ministry_duid
           OR NOT coalesce(asked OPERATOR(pg_catalog.@>) to_jsonb(NEW.reviewed_ministry_duid),false)
           OR NOT stewardship_ministry_followup_authorized_v1(NEW.actor_id,NEW.reviewed_ministry_duid)
           -- Never a second current request about one Member and Ministry.
           OR EXISTS (SELECT 1 FROM stewardship_ministry_request other
               JOIN stewardship_submission history ON history.id=other.submission_id
               JOIN stewardship_submission own ON own.id=target.submission_id
               WHERE other.id<>target.id AND history.family_id=own.family_id
                 AND history.campaign_id=own.campaign_id AND history.mode=own.mode
                 AND history.rehearsal_epoch_id IS NOT DISTINCT FROM own.rehearsal_epoch_id
                 AND other.entity_kind=target.entity_kind
                 AND other.entity_key=target.entity_key
                 AND NEW.reviewed_ministry_duid IN (other.ministry_duid,
                     other.reviewed_ministry_duid)
                 AND other.state NOT IN ('cancelled','superseded'))))
    THEN RAISE EXCEPTION 'Ministry follow-up change is not valid for this request'
        USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;

-- Entered in ParishSoft's tick.
-- Newest definition: 0148_ministry_terminal_undo.sql.
CREATE OR REPLACE FUNCTION public.stewardship_ministry_roster_entry_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE target public.stewardship_ministry_request%ROWTYPE; campaign uuid;
        latest public.stewardship_ministry_roster_entry%ROWTYPE;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Roster entry history is immutable' USING ERRCODE='23514';
    END IF;
    SELECT * INTO target FROM public.stewardship_ministry_request
        WHERE id=NEW.request_id FOR NO KEY UPDATE;
    SELECT campaign_id INTO campaign FROM public.stewardship_submission
        WHERE id=target.submission_id
          AND public.stewardship_answers_open_v1(rehearsal_epoch_id,campaign_id);
    SELECT * INTO latest FROM public.stewardship_ministry_roster_entry
        WHERE request_id=NEW.request_id ORDER BY sequence DESC LIMIT 1;
    IF target.id IS NULL OR campaign IS NULL
       OR target.state<>'resolved'
       OR target.outcome NOT IN ('joined','leave_confirmed')
       OR target.outcome IS NULL
       OR target.resolution_source_id IS NOT NULL
       OR NOT public.stewardship_export_authorized_v1(NEW.actor_id)
       OR NOT public.stewardship_export_admitted_v1(campaign,true)
       OR NEW.sequence IS DISTINCT FROM coalesce(latest.sequence,0)+1
       OR NEW.sequence>=9223372036854775807
       OR NEW.entered IS NOT DISTINCT FROM coalesce(latest.entered,false)
    THEN RAISE EXCEPTION 'Roster entry lacks current authority, request or sequence'
        USING ERRCODE='23514'; END IF;
    -- Clearing the tick is Back to review of Entered in ParishSoft (#1840):
    -- only with that undo's revision, just recorded on this request by the
    -- same actor and request key, which kept the decision and has its note.
    -- (The other way round, an undo revision of a ticked request without
    -- this clearing, is not refused here: the revision guard cannot see a
    -- row written after it, and a deferred check would be another trigger
    -- for every closure to track. workflows/review.py records both in one
    -- transaction; a revision alone would only advance the version.)
    IF NOT NEW.entered AND NOT EXISTS (SELECT 1 FROM public.stewardship_ministry_revision r
           WHERE r.request_id=target.id AND r.actor_id=NEW.actor_id
             AND r.request_key=NEW.request_key AND r.expected_version=target.version-1
             AND r.state='resolved' AND r.outcome=target.outcome
             AND r.decision_note ~ '\S')
    THEN RAISE EXCEPTION 'Clearing Entered in ParishSoft needs its Back to review with a note'
        USING ERRCODE='23514'; END IF;
    -- Attribution time is database-owned.
    NEW.created_at:=statement_timestamp();
    RETURN NEW;
END $$;

-- A change on an Update ParishSoft plan.
-- Newest definition: 0087_publication_plans.sql.
CREATE OR REPLACE FUNCTION public.stewardship_publication_field_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE entity public.stewardship_publication_entity%ROWTYPE;
        plan_campaign uuid; plan_time timestamptz;
        proposal public.stewardship_proposed_change%ROWTYPE; response_campaign uuid;
        by_hand boolean; approved boolean; checkable boolean;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Publication plan fields are immutable' USING ERRCODE='23514';
    END IF;
    SELECT * INTO entity FROM public.stewardship_publication_entity WHERE id=NEW.entity_id;
    SELECT campaign_id, created_at INTO plan_campaign, plan_time
        FROM public.stewardship_publication_plan WHERE id=entity.plan_id;
    -- Share-locked, so no decision or edit lands before the plan commits.
    SELECT * INTO proposal FROM public.stewardship_proposed_change
        WHERE id=NEW.proposal_id FOR SHARE;
    SELECT campaign_id INTO response_campaign FROM public.stewardship_submission
        WHERE id=proposal.submission_id
          AND public.stewardship_answers_open_v1(rehearsal_epoch_id,campaign_id);
    -- The planner's rules (responses.publication.plan_entity): By hand for
    -- anything not an API-writable Member field; otherwise Not approved
    -- unless approved; an approved row reconciliation holds in conflict is
    -- a conflict whatever ParishSoft now holds.
    by_hand:=proposal.handling<>'api' OR entity.entity_kind<>'member';
    approved:=proposal.decision='approved';
    checkable:=NOT by_hand AND approved AND proposal.execution<>'conflict';
    IF entity.id IS NULL OR plan_time IS DISTINCT FROM transaction_timestamp()
       OR NEW.actor_id IS NOT NULL OR proposal.id IS NULL
       OR response_campaign IS DISTINCT FROM plan_campaign
       OR proposal.entity_kind IS DISTINCT FROM entity.entity_kind
       OR proposal.entity_key IS DISTINCT FROM entity.entity_key
       OR proposal.field IS DISTINCT FROM NEW.field
       OR proposal.version IS DISTINCT FROM NEW.proposal_version
       OR proposal.execution NOT IN ('pending','failed','conflict')
       OR (CASE NEW.outcome
            WHEN 'by_hand' THEN NOT by_hand
            WHEN 'not_approved' THEN by_hand OR approved
            WHEN 'conflict' THEN by_hand OR NOT approved
            ELSE NOT checkable END)
    THEN RAISE EXCEPTION 'Publication plan field differs from its census change'
        USING ERRCODE='23514'; END IF;
    NEW.created_at:=transaction_timestamp();
    RETURN NEW;
END $$;

-- What a ParishSoft refresh found for an item marked entered.
-- Newest definition: 0189_commitment_roster_date.sql.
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
        -- compared without its country and ZIP+4 suffix (#1749).
        matches := CASE
            WHEN change.field='new_member' THEN NEW.observed->'value'='true'::jsonb
            WHEN change.field='home_address' THEN
                stewardship_refresh_address_key_v1(NEW.observed->'value')
                IS NOT DISTINCT FROM stewardship_refresh_address_key_v1(carried)
            ELSE stewardship_response_comparison_v1(change.field,NEW.observed->'value')
                IS NOT DISTINCT FROM stewardship_response_comparison_v1(change.field,carried) END;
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
                   AND (stewardship_response_comparison_v1(change.field,NEW.observed->'value')
                        IS NOT DISTINCT FROM
                        stewardship_response_comparison_v1(change.field,marked->'value'))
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
        IF request.id IS NULL OR family IS NULL OR request.entity_kind<>'member'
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
        roster := stewardship_response_ministry_held_v1(NEW.snapshot_id,family,
            request.entity_key,CASE WHEN request.outcome IN ('joined','leave_confirmed')
                THEN coalesce(request.reviewed_ministry_duid,request.ministry_duid)
                ELSE request.ministry_duid END,
            stewardship_ministry_roster_date_v1((SELECT s.campaign_id
                FROM stewardship_submission s WHERE s.id=request.submission_id),
                NEW.snapshot_id));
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

-- Review one at a time's runs.
-- Newest definition: 0178_review_run.sql.
CREATE OR REPLACE FUNCTION public.stewardship_review_run_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE closed boolean;
BEGIN
    IF jsonb_typeof(NEW.subjects) IS DISTINCT FROM 'array'
       OR jsonb_array_length(NEW.subjects) NOT BETWEEN 1 AND 5000
       OR jsonb_typeof(NEW.filters) IS DISTINCT FROM 'object'
       OR NEW.position > jsonb_array_length(NEW.subjects)
    THEN RAISE EXCEPTION 'Review run sequence is out of bounds'
        USING ERRCODE='23514'; END IF;
    IF TG_OP='UPDATE' AND (OLD.finished_at IS NOT NULL
       OR NEW.id<>OLD.id OR NEW.user_id<>OLD.user_id
       OR NEW.campaign_id<>OLD.campaign_id OR NEW.stream<>OLD.stream
       OR NEW.filters<>OLD.filters OR NEW.sort<>OLD.sort
       OR NEW.subjects<>OLD.subjects OR NEW.created_at<>OLD.created_at)
    THEN RAISE EXCEPTION 'A started review run keeps its sequence'
        USING ERRCODE='23514'; END IF;
    -- A run started while go-live deletes the Testing records would be
    -- left out of its inventory (#3151). The locks settle a race with Start
    -- go-live: one under way is waited for, and this run is then refused;
    -- one that starts beside this run waits for it, and is then refused if
    -- it had already counted its inventory, without this run (it can be
    -- started again). The campaign row is locked first, as a ParishSoft
    -- refresh, campaign mail and Start go-live lock it before the
    -- credentials row; without it this run's foreign key would lock the
    -- campaign last, at commit, and the two could deadlock.
    IF TG_OP='INSERT' THEN
        PERFORM 1 FROM public.stewardship_campaign c
            WHERE c.id=NEW.campaign_id FOR KEY SHARE;
        SELECT k.go_live_gate INTO closed FROM public.stewardship_campaign_credentials k
            WHERE k.campaign_id=NEW.campaign_id FOR SHARE;
        IF closed THEN RAISE EXCEPTION 'A review run cannot start during go-live'
            USING ERRCODE='23514'; END IF;
    END IF;
    RETURN NEW;
END $$;

DO $check$
BEGIN
    -- The two new functions, once each, with their caller's rights.
    IF (SELECT count(*) FROM pg_proc p
        WHERE p.oid IN (to_regprocedure('public.stewardship_answers_open_v1(uuid,uuid)'),
                to_regprocedure('public.stewardship_addition_rehearsal_v1(uuid,timestamptz)'))
          AND NOT p.prosecdef AND p.provolatile='s'
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp'])<>2
       OR (SELECT count(*) FROM pg_proc p WHERE p.pronamespace='public'::regnamespace
           AND p.proname IN ('stewardship_answers_open_v1','stewardship_addition_rehearsal_v1'))<>2
    THEN
        RAISE EXCEPTION 'Migration 0235: the open answers rule is not installed as declared';
    END IF;
    -- A live answer is open; a rehearsal that does not exist is not.
    IF public.stewardship_answers_open_v1(NULL,NULL) IS NOT TRUE
       OR public.stewardship_answers_open_v1('00000000-0000-0000-0000-000000000000',
            '00000000-0000-0000-0000-000000000000') IS NOT FALSE
       OR public.stewardship_addition_rehearsal_v1('00000000-0000-0000-0000-000000000000',
            statement_timestamp()) IS NOT NULL
    THEN
        RAISE EXCEPTION 'Migration 0235: the open answers rule does not read as declared';
    END IF;
    -- Each review guard asks that rule wherever it read live answers only,
    -- and nowhere reads live answers only.
    IF (SELECT count(*) FROM (VALUES
            ('stewardship_proposal_review_guard_v1',1),
            ('stewardship_proposal_resolution_guard_v1',1),
            ('stewardship_census_addition_guard_v1',4),
            ('stewardship_census_addition_resolution_guard_v1',3),
            ('stewardship_ministry_request_guard_v1',1),
            ('stewardship_ministry_revision_guard_v1',1),
            ('stewardship_ministry_roster_entry_guard_v1',1),
            ('stewardship_publication_field_guard_v1',1),
            ('stewardship_refresh_check_guard_v1',2)
        ) expected(name, asked)
        JOIN pg_proc p ON p.proname=expected.name
            AND p.pronamespace='public'::regnamespace
        WHERE (SELECT count(*) FROM regexp_matches(p.prosrc,
                'public\.stewardship_answers_open_v1\(','g'))=expected.asked
          AND p.prosrc !~ 'mode\s*(=|<>)\s*''live''')<>9
    THEN
        RAISE EXCEPTION 'Migration 0235: a review guard is not installed as declared';
    END IF;
    -- A review run is not stored while go-live deletes the Testing records,
    -- and its guard locks the campaign before its credentials.
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_review_run_guard_v1()')
          AND p.prosrc ~ ('stewardship_campaign c\s+WHERE c\.id=NEW\.campaign_id FOR KEY SHARE;'
              '\s+SELECT k\.go_live_gate INTO closed[^;]*FOR SHARE;'))
    THEN
        RAISE EXCEPTION 'Migration 0235: the review run guard is not installed as declared';
    END IF;
    IF current_setting('stewardship.migration_0235_acl') IS DISTINCT FROM (
    SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
        ORDER BY p.proname),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN (
        'stewardship_proposal_review_guard_v1',
        'stewardship_proposal_resolution_guard_v1',
        'stewardship_census_addition_guard_v1',
        'stewardship_census_addition_resolution_guard_v1',
        'stewardship_ministry_request_guard_v1',
        'stewardship_ministry_revision_guard_v1',
        'stewardship_ministry_roster_entry_guard_v1',
        'stewardship_publication_field_guard_v1',
        'stewardship_refresh_check_guard_v1',
        'stewardship_review_run_guard_v1')) THEN
        RAISE EXCEPTION 'Migration 0235: a replaced guard''s owner, grants or settings changed';
    END IF;
END
$check$;
