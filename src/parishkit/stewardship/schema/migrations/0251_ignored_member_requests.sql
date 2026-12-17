-- Frozen forward migration file 0251 (the repository-wide file sequence,
-- assigned by the coordinator): while a New Member the Family added is
-- Ignored, that person's Ministry requests are set aside with them (#3307;
-- review-pipeline spec, "Requests of an ignored New Member"). This file is
-- installed by its Django migration in the responses app and must never change
-- once released; tests/stewardship/test_schema_migration_files.py pins its
-- digest and checks the copies here against the baseline. Reversing needs its
-- own forward migration.
--
-- stewardship_ministry_request_set_aside_v1 (new) is the one rule. It is a
-- reading: no request row changes, so undoing the Ignore brings each request
-- back with the decision it had.
--
-- Each copied function is its newest earlier definition whole, with only these
-- changes:
--
-- * stewardship_ministry_revision_guard_v1 (0235's body) and
--   stewardship_ministry_roster_entry_guard_v1 (0235's body): no decision, note
--   or Entered in ParishSoft mark on a request that is set aside, whatever page
--   or race it comes from.
-- * The six lists: the worklist, the follow-up packet and By Ministry, each for
--   live answers and for Testing ones (0250's bodies). A request set aside is
--   never the latest, so it is in no current list, count, export or consent; the
--   worklist's every-revision reading still gives it, marked. It keeps no
--   removed Ministry listed in the packet and By Ministry.
--
-- No table, row, index or grant changes. CREATE OR REPLACE keeps the owner and
-- grants, and no function here is or was SECURITY DEFINER.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' owners, grants, rights and settings, compared in the
-- DO block. A transaction-local setting holds them, not a temporary table: the
-- migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0251_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
        ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN (
        'stewardship_ministry_revision_guard_v1',
        'stewardship_ministry_roster_entry_guard_v1',
        'stewardship_ministry_followup_v1',
        'stewardship_ministry_packet_v1',
        'stewardship_ministry_report_v3',
        'stewardship_ministry_followup_v3',
        'stewardship_ministry_packet_v2',
        'stewardship_ministry_report_v5')), true);

-- Whether a Ministry request is set aside: it is for a New Member whom Staff
-- have Ignored, by the newest change for that person in the request's own
-- campaign, mode and rehearsal. Not one that is closed, nor one whose work is
-- done: marked Entered in ParishSoft, or found there by a refresh. Nor a change
-- that says the Family took its New Member back (#3292), which ignores no one.
CREATE FUNCTION public.stewardship_ministry_request_set_aside_v1(request uuid)
    RETURNS boolean LANGUAGE sql STABLE SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT EXISTS (SELECT 1 FROM stewardship_ministry_request r
        JOIN stewardship_submission s ON s.id=r.submission_id
        CROSS JOIN LATERAL (
            SELECT p.decision,p.execution,p.submitted_value
            FROM stewardship_submission a
            JOIN stewardship_proposed_change p ON p.submission_id=a.id
                AND p.entity_kind='proposed_member' AND p.entity_key=r.entity_key
                AND p.field='new_member'
            WHERE a.family_id=s.family_id AND a.campaign_id=s.campaign_id AND a.mode=s.mode
              AND a.rehearsal_epoch_id IS NOT DISTINCT FROM s.rehearsal_epoch_id
            ORDER BY a.family_version DESC LIMIT 1) person
        WHERE r.id=request AND r.entity_kind='proposed_member'
          AND r.state NOT IN ('cancelled','superseded') AND r.resolution_source_id IS NULL
          AND person.decision='ignored' AND person.execution IN ('pending','conflict','failed')
          AND coalesce(person.submitted_value,'null'::jsonb)<>'null'::jsonb
          AND NOT coalesce((SELECT tick.entered FROM stewardship_ministry_roster_entry tick
              WHERE tick.request_id=r.id ORDER BY tick.sequence DESC LIMIT 1),false))
$$;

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
       -- Set aside with its ignored New Member: nobody decides it until the
       -- Ignore is undone (#3307).
       OR public.stewardship_ministry_request_set_aside_v1(target.id)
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
       -- Set aside with its ignored New Member (#3307).
       OR (NEW.entered AND public.stewardship_ministry_request_set_aside_v1(target.id))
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

CREATE OR REPLACE FUNCTION public.stewardship_ministry_followup_v1(
    campaign_uuid uuid, filters jsonb, operational boolean, ministry_scope bigint[],
    viewer uuid, request_uuid uuid DEFAULT NULL,
    page_limit integer DEFAULT NULL, page_offset integer DEFAULT 0
) RETURNS jsonb LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
WITH selected AS MATERIALIZED (
    SELECT c.id,cc.name,cc.timezone,cc.values,
        CASE WHEN c.state='archived' THEN cc.configuration_id
             ELSE sys.active_configuration_id END AS configuration_id,
        CASE WHEN c.state='archived' THEN k.source_snapshot_id
             ELSE sc.snapshot_id END AS source_id
    FROM stewardship_campaign c
    JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id
    CROSS JOIN stewardship_system_configuration sys
    LEFT JOIN stewardship_campaign_credentials k ON k.campaign_id=c.id
    LEFT JOIN stewardship_source_current sc ON sc.singleton
    WHERE c.id=campaign_uuid
), source AS MATERIALIZED (
    SELECT x.*,s.promoted_at AS source_as_of,statement_timestamp() AS observed_at
    FROM selected x JOIN stewardship_source_snapshot s ON s.id=x.source_id
    WHERE s.state='promoted' AND s.compacted_at IS NULL
        AND x.values->'modules' OPERATOR(pg_catalog.?) 'ministry'
), ministries AS MATERIALIZED (
    -- Widen before filtering, as the Ministry report does, so an unsupported
    -- configured ID cannot become an outage through predicate reordering.
    SELECT n.duid::bigint AS duid,
        coalesce(nullif(btrim(p.canonical::jsonb->>'name'),''),
            'Unavailable Ministry') AS name,
        n.in_campaign
    FROM source x
    -- The campaign's selections plus any Ministry it no longer selects that
    -- still has a current request (not cancelled or replaced) from this
    -- campaign (#342): removing a Ministry never hides answers already given;
    -- they are marked not in_campaign. A request for a Member no longer in
    -- ParishSoft (#1217) does not keep one listed (#1219), as it is never
    -- counted or listed under it.
    -- Staff and Administrators still get it where they list such requests:
    -- by id, and with the presence filters 'gone' and 'any'. An edited
    -- request (#1684) holds only its Ministry in force, the one the Edit
    -- carried it to (#2331).
    CROSS JOIN LATERAL (
        SELECT n.duid,true FROM jsonb_array_elements_text(x.values->'ministry_duids') n(duid)
        UNION
        SELECT DISTINCT d.duid::text,false
        FROM stewardship_submission s
        JOIN stewardship_ministry_request r ON r.submission_id=s.id
        JOIN stewardship_family_campaign f ON f.id=s.family_id
        CROSS JOIN LATERAL (VALUES (coalesce(r.reviewed_ministry_duid,r.ministry_duid))) d(duid)
        WHERE s.campaign_id=x.id AND s.mode='live' AND d.duid IS NOT NULL
          AND r.state NOT IN ('cancelled','superseded')
          AND NOT x.values->'ministry_duids' OPERATOR(pg_catalog.@>) to_jsonb(d.duid)
          AND (r.entity_kind<>'member'
              OR (operational AND (request_uuid IS NOT NULL
                  OR coalesce(filters->>'presence','current') IN ('gone','any')))
              OR stewardship_member_source_status_v1(
                  x.source_id,r.entity_key,f.family_duid)='current')
    ) n(duid,in_campaign)
    LEFT JOIN stewardship_snapshot_ministry m
        ON m.snapshot_id=x.source_id AND m.source_key=n.duid
    LEFT JOIN stewardship_source_ministry p ON p.id=m.payload_id
    WHERE n.duid::bigint BETWEEN 1 AND 2147483647
      AND (operational OR n.duid::bigint=ANY(ministry_scope::bigint[]))
), requests AS MATERIALIZED (
    -- A request is in the reader's scope by its Ministry in force: the one
    -- an Edit carried forward (#1684), else the Family's, so only that
    -- Ministry's leaders see it (Administrator, #2331).
    -- Its latest version is found across every request first, so scope
    -- never changes which version is latest. A Ministry outside the
    -- reader's scope is still named, from the same snapshot.
    SELECT q.*,
        coalesce(m.name,(SELECT coalesce(nullif(btrim(p.canonical::jsonb->>'name'),''),
                'Unavailable Ministry')
            FROM stewardship_snapshot_ministry sm
            JOIN stewardship_source_ministry p ON p.id=sm.payload_id
            WHERE sm.snapshot_id=x.source_id AND sm.source_key=q.ministry_duid::text),
            'Unavailable Ministry') AS ministry_name,
        coalesce(m.in_campaign,
            x.values->'ministry_duids' OPERATOR(pg_catalog.@>) to_jsonb(q.ministry_duid)) AS in_campaign,
        CASE WHEN q.reviewed_ministry_duid IS NOT NULL THEN coalesce(e.name,
            (SELECT coalesce(nullif(btrim(p.canonical::jsonb->>'name'),''),
                'Unavailable Ministry')
            FROM stewardship_snapshot_ministry sm
            JOIN stewardship_source_ministry p ON p.id=sm.payload_id
            WHERE sm.snapshot_id=x.source_id
              AND sm.source_key=q.reviewed_ministry_duid::text),
            'Unavailable Ministry') END AS reviewed_ministry_name
    FROM (
        SELECT r.*,s.submitted_at,f.family_duid,
            -- Each request that stands counts as the latest, whatever came
            -- after it, until it is withdrawn or replaced (#3325).
            -- One set aside with its ignored New Member never does, and gives
            -- no consent: it is history's until the Ignore is undone (#3307).
            CASE WHEN r.entity_kind='proposed_member'
                AND public.stewardship_ministry_request_set_aside_v1(r.id) THEN 1+row_number() OVER versions
                WHEN row_number() OVER versions=1
                OR public.stewardship_ministry_request_stands_v1(r.state,r.outcome,r.parish_added) THEN 1
                ELSE row_number() OVER versions END AS revision
        FROM source x
        JOIN stewardship_submission s ON s.campaign_id=x.id AND s.mode='live'
        JOIN stewardship_ministry_request r ON r.submission_id=s.id
        JOIN stewardship_family_campaign f ON f.id=s.family_id
        WINDOW versions AS (PARTITION BY s.family_id,r.entity_kind,r.entity_key,
            r.ministry_duid ORDER BY s.family_version DESC,r.id)
    ) q CROSS JOIN source x
    LEFT JOIN ministries m ON m.duid=q.ministry_duid
    LEFT JOIN ministries e ON e.duid=q.reviewed_ministry_duid
    WHERE CASE WHEN q.reviewed_ministry_duid IS NULL THEN m.duid ELSE e.duid END
        IS NOT NULL
), named AS MATERIALIZED (
    -- A Member is named "Last, first" (UX conventions, "Family and Member
    -- names", #932), so the name sort orders by surname; the search also
    -- matches the given-name-first form shown before.
    SELECT r.*,coalesce(nullif(concat_ws(', ',
            nullif(stewardship_name_strip_v1(n.last_name),''),
            nullif(stewardship_name_strip_v1(n.first_name),'')),''),
            -- No name (NULL) for a Member the data no longer has in this
            -- Family: the page shows its ParishSoft status badge alone, and
            -- it sorts after the names (#1216). A present Member, or one the
            -- Family added, without a usable name reads as such.
            CASE WHEN r.entity_kind<>'member' OR p.id IS NOT NULL
                THEN 'Name not recorded in ParishSoft' END) AS member_name,
        coalesce(nullif(btrim(concat_ws(' ',n.first_name,n.last_name)),''),
            CASE WHEN r.entity_kind<>'member' OR p.id IS NOT NULL
                THEN 'Name not recorded in ParishSoft' END) AS member_search_name,
        -- "Cannot participate in any ministries" (#247) explains a leave.
        coalesce(s.answers#>ARRAY['service',
            CASE WHEN r.entity_kind='member' THEN 'members' ELSE 'proposed_members' END,
            r.entity_key,'cannot_serve']='true'::jsonb,false) AS cannot_serve,
        -- Whether ParishSoft still has the Member in this Family (#1217),
        -- worked out only for the rows the filters below keep; NULL for a
        -- Member the Family added on the form.
        CASE WHEN r.entity_kind='member' THEN stewardship_member_source_status_v1(
            x.source_id,r.entity_key,r.family_duid) END AS member_status
    FROM requests r CROSS JOIN source x
    JOIN stewardship_submission s ON s.id=r.submission_id
    LEFT JOIN stewardship_snapshot_member sm
        ON r.entity_kind='member' AND sm.snapshot_id=x.source_id
        AND sm.source_key=r.entity_key
    LEFT JOIN stewardship_source_member p ON p.id=sm.payload_id
        AND p.family_key=r.family_duid::text
    CROSS JOIN LATERAL (SELECT
        CASE WHEN r.entity_kind='member' THEN p.canonical::jsonb->>'firstName'
            ELSE s.answers->'proposed_members'->r.entity_key->>'first_name' END,
        CASE WHEN r.entity_kind='member' THEN p.canonical::jsonb->>'lastName'
            ELSE s.answers->'proposed_members'->r.entity_key->>'last_name' END
    ) n(first_name,last_name)
    WHERE CASE WHEN request_uuid IS NOT NULL THEN r.id=request_uuid ELSE
        ((filters->>'history')='all' OR (r.revision=1
            AND r.state NOT IN ('cancelled','superseded')))
        -- The Ministry filter finds a request under its Ministry in force
        -- only, as By Ministry counts it (#2331).
        AND ((filters->>'ministry')=''
            OR coalesce(r.reviewed_ministry_duid,r.ministry_duid)::text=(filters->>'ministry'))
        AND ((filters->>'action')='any' OR r.action=(filters->>'action'))
        AND ((filters->>'state')='any' OR r.state=(filters->>'state')
            OR ((filters->>'state')='unresolved'
                AND r.state IN ('new','assigned','in_progress')))
        AND ((filters->>'outcome')='any' OR r.outcome=(filters->>'outcome'))
        AND ((filters->>'assignee')='any'
            OR ((filters->>'assignee')='mine' AND r.assignee_id=viewer)
            OR ((filters->>'assignee')='unassigned' AND r.assignee_id IS NULL)
            OR r.assignee_id::text=(filters->>'assignee')) END
        -- A request for a Member no longer in ParishSoft (#1217) never
        -- reaches a Ministry leader, even by its own id. Staff and
        -- Administrators open one by id, list only those with the
        -- presence filter 'gone' (none by default), and every request
        -- with 'any' (Roster changes to enter). The standing is worked
        -- out last, only for rows the cheaper tests keep.
        AND CASE WHEN operational AND (request_uuid IS NOT NULL
                OR coalesce(filters->>'presence','current')='any') THEN true
            WHEN r.entity_kind<>'member'
                THEN NOT (operational AND request_uuid IS NULL
                    AND coalesce(filters->>'presence','current')='gone')
            ELSE (stewardship_member_source_status_v1(
                x.source_id,r.entity_key,r.family_duid)<>'current')
                =(operational AND request_uuid IS NULL
                    AND coalesce(filters->>'presence','current')='gone') END
), filtered AS MATERIALIZED (
    SELECT * FROM named WHERE request_uuid IS NOT NULL OR (filters->>'search')=''
        OR position(lower((filters->>'search')) IN lower(member_name))>0
        OR position(lower((filters->>'search')) IN lower(member_search_name))>0
        OR position(lower((filters->>'search')) IN lower(ministry_name))>0
        OR position(lower((filters->>'search')) IN lower(coalesce(reviewed_ministry_name,'')))>0
), page AS MATERIALIZED (
    SELECT *,row_number() OVER (ORDER BY
        CASE WHEN (filters->>'sort')='name' THEN lower(member_name) END,
        CASE WHEN (filters->>'sort')='ministry' THEN lower(ministry_name) END,
        CASE WHEN (filters->>'sort')='oldest' THEN submitted_at END,
        submitted_at DESC,id) AS ordinal
    FROM filtered ORDER BY ordinal LIMIT page_limit OFFSET page_offset
), detail AS (
    SELECT r.ordinal,r.id,r.version,r.ministry_duid,r.ministry_name,r.in_campaign,r.member_name,
        r.entity_kind,r.action,r.state,r.outcome,r.assignee_id,r.submitted_at,
        r.cannot_serve,r.member_status,
        r.reviewed_ministry_duid,r.reviewed_ministry_name,r.parish_added,r.added_in_place_of_id,
        r.resolved_at,r.resolution_source_id IS NOT NULL AS source_resolved,
        r.revision=1 AS latest,
        r.entity_kind='proposed_member'
            AND public.stewardship_ministry_request_set_aside_v1(r.id) AS set_aside,
        r.state IN ('new','assigned','in_progress') AS open,
        h.notes,h.email_contact_at,h.phone_contact_at,h.last_contact_at
    FROM page r LEFT JOIN LATERAL (
        SELECT (array_agg(v.notes ORDER BY c.depth,v.expected_version DESC))[1] AS notes,
            max(v.contact_at) FILTER (WHERE v.contact_channel='email') AS email_contact_at,
            max(v.contact_at) FILTER (WHERE v.contact_channel='phone') AS phone_contact_at,
            max(v.contact_at) AS last_contact_at
        FROM stewardship_ministry_workflow_chain_v1(r.id) c
        JOIN stewardship_ministry_revision v ON v.request_id=c.request_id
    ) h ON true
)
SELECT CASE WHEN NOT z.values->'modules' OPERATOR(pg_catalog.?) 'ministry'
    THEN jsonb_build_object('disabled',true)
    WHEN x.id IS NULL THEN jsonb_build_object('unavailable',true)
    ELSE jsonb_build_object(
    'authorized',EXISTS(SELECT 1 FROM ministries),
    'metadata',jsonb_build_object('id',x.id,'name',x.name,'timezone',x.timezone,
        'source_as_of',x.source_as_of,'observed_at',x.observed_at),
    'ministries',coalesce((SELECT jsonb_agg(jsonb_build_object('duid',duid,'name',name,'in_campaign',in_campaign)
        ORDER BY lower(name),duid) FROM ministries),'[]'::jsonb),
    'total',(SELECT count(*) FROM filtered),
    'rows',coalesce((SELECT jsonb_agg(to_jsonb(d)-'ordinal' ORDER BY ordinal)
        FROM detail d),'[]'::jsonb)) END
FROM selected z LEFT JOIN source x ON true;
$$;

CREATE OR REPLACE FUNCTION public.stewardship_ministry_packet_v1(
    campaign_uuid uuid, selection bigint[], include_history boolean,
    operational boolean, ministry_scope bigint[]
) RETURNS jsonb LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
WITH selected AS MATERIALIZED (
    SELECT c.id,cc.name,cc.timezone,cc.values,cc.start_date,cc.end_date,
        CASE WHEN c.state='archived' THEN cc.configuration_id
             ELSE sys.active_configuration_id END AS configuration_id,
        CASE WHEN c.state='archived' THEN k.source_snapshot_id
             ELSE sc.snapshot_id END AS source_id
    FROM stewardship_campaign c
    JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id
    CROSS JOIN stewardship_system_configuration sys
    LEFT JOIN stewardship_campaign_credentials k ON k.campaign_id=c.id
    LEFT JOIN stewardship_source_current sc ON sc.singleton
    WHERE c.id=campaign_uuid
), source AS MATERIALIZED (
    SELECT x.*,s.generation AS source_generation,s.promoted_at AS source_as_of,
        statement_timestamp() AS observed_at
    FROM selected x JOIN stewardship_source_snapshot s ON s.id=x.source_id
    WHERE s.state='promoted' AND s.compacted_at IS NULL
        AND x.values->'modules' OPERATOR(pg_catalog.?) 'ministry'
), scoped AS MATERIALIZED (
    -- Widen before filtering, as the Ministry report does, so an unsupported
    -- configured ID cannot become an outage through predicate reordering.
    SELECT n.duid::bigint AS duid,n.in_campaign FROM source x
    -- The campaign's selections plus any Ministry it no longer selects that
    -- still has a current request (not cancelled or replaced) from this
    -- campaign (#342): removing a Ministry never hides answers already given;
    -- they are marked not in_campaign. A request for a Member no longer in
    -- ParishSoft (#1217) does not keep one listed (#1219), as it is never
    -- counted or listed under it. A request edited into another Ministry
    -- (#1684) holds only that one, its Ministry in force (#2331).
    CROSS JOIN LATERAL (
        SELECT n.duid,true FROM jsonb_array_elements_text(x.values->'ministry_duids') n(duid)
        UNION
        SELECT DISTINCT d.duid::text,false
        FROM stewardship_submission s
        JOIN stewardship_ministry_request r ON r.submission_id=s.id
        JOIN stewardship_family_campaign f ON f.id=s.family_id
        CROSS JOIN LATERAL (VALUES (coalesce(r.reviewed_ministry_duid,r.ministry_duid))) d(duid)
        WHERE s.campaign_id=x.id AND s.mode='live' AND d.duid IS NOT NULL
          AND r.state NOT IN ('cancelled','superseded')
          -- Nor does one set aside with its ignored New Member (#3307).
          AND NOT (r.entity_kind='proposed_member'
              AND public.stewardship_ministry_request_set_aside_v1(r.id))
          AND NOT x.values->'ministry_duids' OPERATOR(pg_catalog.@>) to_jsonb(d.duid)
          AND (r.entity_kind<>'member'
              OR stewardship_member_source_status_v1(
                  x.source_id,r.entity_key,f.family_duid)='current')
    ) n(duid,in_campaign)
    WHERE n.duid::bigint BETWEEN 1 AND 2147483647
      AND (operational OR n.duid::bigint=ANY(ministry_scope::bigint[]))
), chairs AS MATERIALIZED (
    -- One pass over the snapshot roster for every Ministry at once. This runs
    -- inside the capture trigger while it holds the shared work lock, so a
    -- per-Ministry rescan would stall Staff follow-up for a parish-wide packet.
    -- Names only, from current roster evidence: an ASCII Chairperson role held
    -- by an active Member. Listing a name needs no contact or login.
    SELECT role.ministry_key,
        jsonb_agg(role.name ORDER BY lower(role.name),role.name) AS names
    FROM (SELECT DISTINCT rp.ministry_key,
            btrim(concat_ws(' ',mp.canonical::jsonb->>'firstName',
                mp.canonical::jsonb->>'lastName')) AS name
        FROM source x
        JOIN stewardship_snapshot_roster rm ON rm.snapshot_id=x.source_id
        JOIN stewardship_source_roster rp ON rp.id=rm.payload_id
        CROSS JOIN LATERAL (SELECT rp.canonical::jsonb AS payload) r
        JOIN stewardship_snapshot_member sm ON sm.snapshot_id=x.source_id
            AND sm.source_key=rp.member_key
        JOIN stewardship_source_member mp ON mp.id=sm.payload_id
        WHERE r.payload->'current'='true'::jsonb
            AND mp.canonical::jsonb->'active'='true'::jsonb
            AND (r.payload->>'ministryRoleName') ~ '^[ -~]+$'
            AND lower(r.payload->>'ministryRoleName')='chairperson'
    ) role WHERE role.name<>'' GROUP BY role.ministry_key
), ministries AS MATERIALIZED (
    SELECT d.duid,d.in_campaign,
        coalesce(nullif(btrim(p.canonical::jsonb->>'name'),''),
            'Unavailable Ministry') AS name,
        coalesce(c.names,'[]'::jsonb) AS chairs
    FROM scoped d CROSS JOIN source x
    LEFT JOIN stewardship_snapshot_ministry m
        ON m.snapshot_id=x.source_id AND m.source_key=d.duid::text
    LEFT JOIN stewardship_source_ministry p ON p.id=m.payload_id
    LEFT JOIN chairs c ON c.ministry_key=d.duid::text
    WHERE selection IS NULL OR d.duid=ANY(selection::bigint[])
), answered AS MATERIALIZED (
    -- Each Member's current answer to cannot participate in any ministries
    -- (physical limitations): the one in the Family's latest live
    -- submission that answers it for that Member (lists them under
    -- 'service'). A Member so answered shares no unpublished contact with
    -- leaders on any of their requests, current or history, until a later
    -- submission answers it for them without the box (Administrator,
    -- #1591). A submission that leaves the Member out (reported moved out or
    -- deceased) does not clear it; a Member never answered is not hidden.
    -- Only an entry whose box is a JSON boolean is an answer, so a
    -- malformed one (which the guards refuse) cannot clear the box.
    -- A Member the Family added and the ParishSoft Member a refresh linked
    -- them to (stewardship_added_member_link, #1670) are one person, so a
    -- checked box as either key's current answer also withholds the other
    -- key's requests. The link only ever adds a checked box: it never lets
    -- a request share that would not share without it, so a link the
    -- evidence got wrong can only hide more.
    -- One sort over the campaign's live submissions of Families with a
    -- request here, joined by Member, not a lookup per request.
    SELECT v.family_id,o.kind,o.key,bool_or(v.cannot_serve) AS cannot_serve FROM (
    SELECT DISTINCT ON (s.family_id,g.kind,e.key) s.family_id,g.kind,e.key,
        e.value->'cannot_serve'='true'::jsonb AS cannot_serve
    FROM source x JOIN stewardship_submission s
        ON s.campaign_id=x.id AND s.mode='live'
    CROSS JOIN LATERAL (VALUES ('member','members'),
        ('proposed_member','proposed_members')) g(kind,grp)
    CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(
        s.answers->'service'->g.grp)='object'
        THEN s.answers->'service'->g.grp END) e
    WHERE jsonb_typeof(e.value->'cannot_serve')='boolean'
        AND s.family_id IN (SELECT q.family_id FROM stewardship_submission q
        JOIN stewardship_ministry_request r ON r.submission_id=q.id
        JOIN ministries m ON m.duid IN (r.ministry_duid,r.reviewed_ministry_duid)
        WHERE q.campaign_id=x.id AND q.mode='live')
    ORDER BY s.family_id,g.kind,e.key,s.family_version DESC
    ) v
    LEFT JOIN stewardship_added_member_link l ON l.family_id=v.family_id
        AND ((v.kind='member' AND l.member_key=v.key)
            OR (v.kind='proposed_member' AND l.proposed_key=v.key))
    CROSS JOIN LATERAL (VALUES (v.kind,v.key),
        (CASE v.kind WHEN 'member' THEN 'proposed_member' ELSE 'member' END,
            CASE v.kind WHEN 'member' THEN l.proposed_key::text
                ELSE l.member_key::text END)) o(kind,key)
    WHERE o.key IS NOT NULL
    GROUP BY v.family_id,o.kind,o.key
), requests AS MATERIALIZED (
    -- A request is listed, with its contact details, only under its current
    -- Ministry (#1718): the one an Edit carried forward (#1684), whose
    -- leaders now decide it, else the Family's. The versions are numbered
    -- over whole chains (every version of a Member's requests to one Family
    -- Ministry) before scope applies, so the reader's scope never changes
    -- which version is latest.
    SELECT q.* FROM (
        SELECT r.id,r.entity_kind,r.entity_key,
            coalesce(r.reviewed_ministry_duid,r.ministry_duid) AS ministry_duid,
            r.action,r.state,r.outcome,r.submission_id,s.submitted_at,f.family_duid,
            -- Each request that stands counts as the latest, whatever came
            -- after it, until it is withdrawn or replaced (#3325).
            -- One set aside with its ignored New Member never does, and gives
            -- no consent: it is history's until the Ignore is undone (#3307).
            CASE WHEN r.entity_kind='proposed_member'
                AND public.stewardship_ministry_request_set_aside_v1(r.id) THEN 1+row_number() OVER versions
                WHEN row_number() OVER versions=1
                OR public.stewardship_ministry_request_stands_v1(r.state,r.outcome,r.parish_added) THEN 1
                ELSE row_number() OVER versions END AS revision
        FROM source x
        JOIN stewardship_submission s ON s.campaign_id=x.id AND s.mode='live'
        JOIN stewardship_ministry_request r ON r.submission_id=s.id
        JOIN stewardship_family_campaign f ON f.id=s.family_id
        -- Only whole chains a scoped Ministry holds, as the Family's or an
        -- Edit's, are read; the subquery names the campaign by its
        -- parameter, so it runs once rather than per row.
        WHERE r.ministry_duid IN (SELECT duid FROM ministries)
           OR (s.family_id,r.entity_kind,r.entity_key,r.ministry_duid) IN (
               SELECT es.family_id,e.entity_kind,e.entity_key,e.ministry_duid
               FROM stewardship_submission es
               JOIN stewardship_ministry_request e ON e.submission_id=es.id
               WHERE es.campaign_id=campaign_uuid AND es.mode='live'
                 AND e.reviewed_ministry_duid IN (SELECT duid FROM ministries))
        WINDOW versions AS (PARTITION BY s.family_id,r.entity_kind,r.entity_key,
            r.ministry_duid ORDER BY s.family_version DESC,r.id)
    ) q JOIN ministries m ON m.duid=q.ministry_duid
), latest AS MATERIALIZED (
    SELECT r.*,p.canonical::jsonb AS person,
        -- A standing request (this is its latest version) is its Member's
        -- consent to be contacted about it by the Ministry's leaders
        -- (#1591); a withdrawn one is not. Nor is any request of a Member
        -- whose current answer ('answered') is cannot participate in any
        -- ministries (physical limitations): those follow the publish
        -- flags (Administrator, #1591), whatever the roster holds.
        r.state NOT IN ('cancelled','superseded') AND a.cannot_serve IS NOT TRUE
            AS consented,
        CASE WHEN r.entity_kind='proposed_member'
            THEN s.answers->'proposed_members'->r.entity_key END AS proposed
    FROM requests r CROSS JOIN source x
    JOIN stewardship_submission s ON s.id=r.submission_id
    LEFT JOIN answered a ON a.family_id=s.family_id
        AND a.kind=r.entity_kind AND a.key=r.entity_key
    LEFT JOIN stewardship_snapshot_member sm
        ON r.entity_kind='member' AND sm.snapshot_id=x.source_id
        AND sm.source_key=r.entity_key
    LEFT JOIN stewardship_source_member p ON p.id=sm.payload_id
        AND p.family_key=r.family_duid::text
    WHERE r.revision=1
        AND (include_history OR r.state IN ('new','assigned','in_progress'))
        -- Not a request for a Member no longer in ParishSoft (#1217).
        AND (r.entity_kind<>'member' OR stewardship_member_source_status_v1(
            x.source_id,r.entity_key,r.family_duid)='current')
), detail AS (
    SELECT r.id,r.ministry_duid,r.entity_kind,r.action,r.state,r.outcome,
        r.submitted_at,
        coalesce(nullif(btrim(concat_ws(' ',
            coalesce(r.person->>'firstName',r.proposed->>'first_name'),
            coalesce(r.person->>'lastName',r.proposed->>'last_name'))),''),
            -- Only current Members and Members the Family added are listed
            -- (#1217), so a missing name is a gap in the data (#1216).
            'Name not recorded in ParishSoft') AS member_name,
        CASE WHEN r.entity_kind='member' THEN r.entity_key::bigint END AS member_duid,
        CASE WHEN r.entity_kind='proposed_member' THEN r.entity_key END AS proposed_id,
        -- Leaders see published values, and the requesting Member's own on
        -- a standing request (#1591); Admins and Staff see operational ones.
        CASE WHEN NOT operational AND NOT r.consented AND coalesce(
            c.value->'publish_email','false'::jsonb)<>'true'::jsonb
            THEN 'not_published' ELSE 'available' END AS email_visibility,
        CASE WHEN operational OR r.consented
            OR c.value->'publish_email'='true'::jsonb
            THEN CASE WHEN r.entity_kind='member' THEN c.value->'emails'
                ELSE jsonb_build_array(jsonb_build_object(
                    'value',r.proposed->>'email')) END END AS emails,
        CASE WHEN NOT operational AND NOT r.consented AND coalesce(
            c.value->'publish_phone','false'::jsonb)<>'true'::jsonb
            THEN 'not_published' ELSE 'available' END AS phone_visibility,
        CASE WHEN operational OR r.consented
            OR c.value->'publish_phone'='true'::jsonb
            THEN CASE WHEN r.entity_kind='member' THEN c.value->'phones'
                ELSE jsonb_build_object('home',r.proposed->>'home_phone',
                    'mobile',r.proposed->>'mobile_phone',
                    'work',r.proposed->>'work_phone') END END AS phones,
        h.email_contact_at,h.phone_contact_at,
        CASE WHEN r.outcome='other' THEN h.notes END AS notes
    FROM latest r CROSS JOIN source x
    LEFT JOIN LATERAL (
        SELECT p.canonical::jsonb AS value FROM stewardship_snapshot_contact m
        JOIN stewardship_source_contact p ON p.id=m.payload_id
        WHERE r.person IS NOT NULL AND m.snapshot_id=x.source_id
            AND m.source_key='member:'||r.entity_key
    ) c ON true
    LEFT JOIN LATERAL (
        SELECT (array_agg(v.notes ORDER BY w.depth,v.expected_version DESC))[1] AS notes,
            max(v.contact_at) FILTER (WHERE v.contact_channel='email') AS email_contact_at,
            max(v.contact_at) FILTER (WHERE v.contact_channel='phone') AS phone_contact_at
        FROM stewardship_ministry_workflow_chain_v1(r.id) w
        JOIN stewardship_ministry_revision v ON v.request_id=w.request_id
    ) h ON true
)
SELECT CASE WHEN NOT z.values->'modules' OPERATOR(pg_catalog.?) 'ministry'
    THEN jsonb_build_object('disabled',true)
    WHEN x.id IS NULL THEN jsonb_build_object('unavailable',true)
    ELSE jsonb_build_object(
    'authorized',EXISTS(SELECT 1 FROM scoped),
    'authorization_scope',jsonb_build_object('capability','ministry_report',
        'operational',operational,'ministries',coalesce((SELECT jsonb_agg(duid ORDER BY duid)
            FROM scoped),'[]'::jsonb)),
    'metadata',jsonb_build_object('id',x.id,'name',x.name,'timezone',x.timezone,
        'source_id',x.source_id,'source_generation',x.source_generation,
        'source_as_of',x.source_as_of,'observed_at',x.observed_at,
        'start_date',x.start_date,'end_date',x.end_date,
        -- Captured raw: the one campaign-year rule lives in the application
        -- and reads the label, then the financial period, then the start date.
        'year_label',x.values->>'year_label','financial',x.values->'financial'),
    'total',(SELECT count(*) FROM detail),
    -- An empty selected Ministry still gets its section: a packet with a
    -- missing page would read as "nothing to do" for the wrong reason.
    'sections',coalesce((SELECT jsonb_agg(jsonb_build_object(
            'duid',m.duid,'name',m.name,'chairs',m.chairs,'in_campaign',m.in_campaign,
            'rows',coalesce((SELECT jsonb_agg(to_jsonb(d)-'ministry_duid'
                ORDER BY lower(d.member_name),d.member_name,d.action,d.id)
                FROM detail d WHERE d.ministry_duid=m.duid),'[]'::jsonb))
        ORDER BY lower(m.name),m.duid) FROM ministries m),'[]'::jsonb)) END
FROM selected z LEFT JOIN source x ON true;
$$;

CREATE OR REPLACE FUNCTION public.stewardship_ministry_report_v3(
    campaign_uuid uuid, filters jsonb, operational boolean, ministry_scope bigint[],
    ministry_id integer DEFAULT NULL, request_action text DEFAULT 'join',
    page_limit integer DEFAULT NULL, page_offset integer DEFAULT 0
) RETURNS jsonb LANGUAGE sql STABLE
-- JIT compilation costs seconds per call at parish size and saves nothing
-- here, as in the directory report. search_path stays first so the proconfig
-- order matches an ALTER FUNCTION ... SET jit TO off on an installed database.
SET search_path TO pg_catalog,public,pg_temp
SET jit TO off AS $$
WITH selected AS MATERIALIZED (
    SELECT c.id,cc.name,cc.timezone,cc.values,
        CASE WHEN c.state='archived' THEN cc.configuration_id
             ELSE sys.active_configuration_id END AS configuration_id,
        CASE WHEN c.state='archived' THEN k.source_snapshot_id
             ELSE sc.snapshot_id END AS source_id
    FROM stewardship_campaign c
    JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id
    CROSS JOIN stewardship_system_configuration sys
    LEFT JOIN stewardship_campaign_credentials k ON k.campaign_id=c.id
    LEFT JOIN stewardship_source_current sc ON sc.singleton
    WHERE c.id=campaign_uuid
), source AS MATERIALIZED (
    SELECT x.*,s.organization_id,s.generation AS source_generation,
        s.promoted_at AS source_as_of,statement_timestamp() AS observed_at,
        (statement_timestamp() AT TIME ZONE stewardship_timezone_name_v1(x.timezone))::date AS report_date
    FROM selected x JOIN stewardship_source_snapshot s ON s.id=x.source_id
    WHERE s.state='promoted' AND s.compacted_at IS NULL
        AND x.values->'modules' OPERATOR(pg_catalog.?) 'ministry'
), ministries AS MATERIALIZED (
    -- Configuration permits signed-64-bit IDs; source/requests accept only
    -- positive signed-32-bit DUIDs. Widen casts before filtering so planner
    -- predicate reordering cannot turn an unsupported draft ID into an outage.
    SELECT n.duid::bigint AS duid,
        coalesce(nullif(btrim(p.canonical::jsonb->>'name'),''),
            'Unavailable Ministry') AS name,
        -- Whether ParishSoft still lists the Ministry (true) or not (NULL);
        -- there is no local inactive override any more (#1267).
        CASE WHEN p.canonical::jsonb->'catalog_present'='true'::jsonb
            THEN true ELSE NULL END AS active,
        n.in_campaign
    FROM source x
    -- The campaign's selections plus any Ministry it no longer selects that
    -- still has a current request (not cancelled or replaced) from this
    -- campaign (#342): removing a Ministry never hides answers already given;
    -- they are marked not in_campaign. A request for a Member no longer in
    -- ParishSoft (#1217) does not keep one listed (#1219), as it is never
    -- counted or listed under it. A request edited into another Ministry
    -- (#1684) holds only that one, its Ministry in force (#2331).
    CROSS JOIN LATERAL (
        SELECT n.duid,true FROM jsonb_array_elements_text(x.values->'ministry_duids') n(duid)
        UNION
        SELECT DISTINCT d.duid::text,false
        FROM stewardship_submission s
        JOIN stewardship_ministry_request r ON r.submission_id=s.id
        JOIN stewardship_family_campaign f ON f.id=s.family_id
        CROSS JOIN LATERAL (VALUES (coalesce(r.reviewed_ministry_duid,r.ministry_duid))) d(duid)
        WHERE s.campaign_id=x.id AND s.mode='live' AND d.duid IS NOT NULL
          AND r.state NOT IN ('cancelled','superseded')
          -- Nor does one set aside with its ignored New Member (#3307).
          AND NOT (r.entity_kind='proposed_member'
              AND public.stewardship_ministry_request_set_aside_v1(r.id))
          AND NOT x.values->'ministry_duids' OPERATOR(pg_catalog.@>) to_jsonb(d.duid)
          AND (r.entity_kind<>'member'
              OR stewardship_member_source_status_v1(
                  x.source_id,r.entity_key,f.family_duid)='current')
    ) n(duid,in_campaign)
    LEFT JOIN stewardship_snapshot_ministry m
        ON m.snapshot_id=x.source_id AND m.source_key=n.duid
    LEFT JOIN stewardship_source_ministry p ON p.id=m.payload_id
    WHERE n.duid::bigint BETWEEN 1 AND 2147483647
      AND (operational OR n.duid::bigint=ANY(ministry_scope::bigint[]))
      AND (ministry_id::integer IS NULL OR n.duid::bigint=ministry_id)
), answered AS MATERIALIZED (
    -- Each Member's current answer to cannot participate in any ministries
    -- (physical limitations): the one in the Family's latest live
    -- submission that answers it for that Member (lists them under
    -- 'service'). A Member so answered shares no unpublished contact with
    -- leaders on any of their requests, current or history, until a later
    -- submission answers it for them without the box (Administrator,
    -- #1591). A submission that leaves the Member out (reported moved out or
    -- deceased) does not clear it; a Member never answered is not hidden.
    -- Only an entry whose box is a JSON boolean is an answer, so a
    -- malformed one (which the guards refuse) cannot clear the box.
    -- A Member the Family added and the ParishSoft Member a refresh linked
    -- them to (stewardship_added_member_link, #1670) are one person, so a
    -- checked box as either key's current answer also withholds the other
    -- key's requests. The link only ever adds a checked box: it never lets
    -- a request share that would not share without it, so a link the
    -- evidence got wrong can only hide more.
    -- One sort over the campaign's live submissions of Families with a
    -- request here, joined by Member, not a lookup per request.
    SELECT v.family_id,o.kind,o.key,bool_or(v.cannot_serve) AS cannot_serve FROM (
    SELECT DISTINCT ON (s.family_id,g.kind,e.key) s.family_id,g.kind,e.key,
        e.value->'cannot_serve'='true'::jsonb AS cannot_serve
    FROM source x JOIN stewardship_submission s
        ON s.campaign_id=x.id AND s.mode='live'
    CROSS JOIN LATERAL (VALUES ('member','members'),
        ('proposed_member','proposed_members')) g(kind,grp)
    CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(
        s.answers->'service'->g.grp)='object'
        THEN s.answers->'service'->g.grp END) e
    WHERE jsonb_typeof(e.value->'cannot_serve')='boolean'
        AND s.family_id IN (SELECT q.family_id FROM stewardship_submission q
        JOIN stewardship_ministry_request r ON r.submission_id=q.id
        JOIN ministries m ON m.duid IN (r.ministry_duid,r.reviewed_ministry_duid)
        WHERE q.campaign_id=x.id AND q.mode='live')
    ORDER BY s.family_id,g.kind,e.key,s.family_version DESC
    ) v
    LEFT JOIN stewardship_added_member_link l ON l.family_id=v.family_id
        AND ((v.kind='member' AND l.member_key=v.key)
            OR (v.kind='proposed_member' AND l.proposed_key=v.key))
    CROSS JOIN LATERAL (VALUES (v.kind,v.key),
        (CASE v.kind WHEN 'member' THEN 'proposed_member' ELSE 'member' END,
            CASE v.kind WHEN 'member' THEN l.proposed_key::text
                ELSE l.member_key::text END)) o(kind,key)
    WHERE o.key IS NOT NULL
    GROUP BY v.family_id,o.kind,o.key
), requests AS MATERIALIZED (
    -- ministry_duid is the request's current Ministry (#1718): the one an
    -- Edit carried forward (#1684), whose leaders now decide it, else the
    -- Family's (family_ministry_duid). Versions and consent are found over
    -- whole chains (every version of a Member's
    -- requests to one Family Ministry) before scope applies, so the
    -- reader's scope never changes either.
    SELECT q.*,
        -- Whether a latest request of the Member to this Ministry stands (is
        -- not withdrawn), listed under the same current Ministry: below.
        q.may_consent AND bool_or(q.revision=1 AND q.state NOT IN ('cancelled','superseded'))
            OVER (PARTITION BY q.family_duid,q.entity_kind,q.entity_key,
                q.family_ministry_duid,q.ministry_duid) AS consented
    FROM (
        SELECT r.id,r.entity_kind,r.entity_key,
            coalesce(r.reviewed_ministry_duid,r.ministry_duid) AS ministry_duid,
            r.ministry_duid AS family_ministry_duid,r.action,r.state,
            r.outcome,r.assignee_id,s.submitted_at,s.family_version,f.family_duid,s.id AS submission_id,
            -- Each request that stands counts as the latest, whatever came
            -- after it, until it is withdrawn or replaced (#3325).
            -- One set aside with its ignored New Member never does, and gives
            -- no consent: it is history's until the Ignore is undone (#3307).
            CASE WHEN r.entity_kind='proposed_member'
                AND public.stewardship_ministry_request_set_aside_v1(r.id) THEN 1+row_number() OVER versions
                WHEN row_number() OVER versions=1
                OR public.stewardship_ministry_request_stands_v1(r.state,r.outcome,r.parish_added) THEN 1
                ELSE row_number() OVER versions END AS revision,
            -- Whether the Member's latest request to this Ministry stands (is
            -- not withdrawn): their consent to be contacted about it by the
            -- leaders of its current Ministry (#1591, #1718). Every version
            -- of it listed under that same Ministry follows the latest, as a
            -- leave request's details do; an earlier version listed under
            -- the Family's Ministry after an Edit carried the latest
            -- elsewhere is not consent to that Ministry's leaders, who no
            -- longer decide it. No request of a Member whose current answer
            -- ('answered') is cannot participate in any ministries (physical
            -- limitations) is consent (Administrator, #1591), whatever the
            -- roster holds; the packet reads the same.
            a.cannot_serve IS NOT TRUE AS may_consent
        FROM source x
        JOIN stewardship_submission s ON s.campaign_id=x.id AND s.mode='live'
        JOIN stewardship_ministry_request r ON r.submission_id=s.id
        JOIN stewardship_family_campaign f ON f.id=s.family_id
        LEFT JOIN answered a ON a.family_id=s.family_id
            AND a.kind=r.entity_kind AND a.key=r.entity_key
        -- Only whole chains a scoped Ministry holds, as the Family's or an
        -- Edit's, are read; the subquery names the campaign by its
        -- parameter, so it runs once rather than per row.
        WHERE r.ministry_duid IN (SELECT duid FROM ministries)
           OR (s.family_id,r.entity_kind,r.entity_key,r.ministry_duid) IN (
               SELECT es.family_id,e.entity_kind,e.entity_key,e.ministry_duid
               FROM stewardship_submission es
               JOIN stewardship_ministry_request e ON e.submission_id=es.id
               WHERE es.campaign_id=campaign_uuid AND es.mode='live'
                 AND e.reviewed_ministry_duid IN (SELECT duid FROM ministries))
        WINDOW versions AS (PARTITION BY s.family_id,r.entity_kind,r.entity_key,
            r.ministry_duid ORDER BY s.family_version DESC,r.id)
    ) q WHERE EXISTS (SELECT 1 FROM ministries m
        WHERE m.duid IN (q.ministry_duid,q.family_ministry_duid))
), summary AS MATERIALIZED (
    -- An edited request (#1684) counts under its Ministry in force only,
    -- where its rows and contact details are listed (named, below) and
    -- the follow-up selection's Ministry filter finds it, so each count
    -- link lists exactly what it counts (Administrator, #2331).
    SELECT m.*,
        count(r.id) FILTER (WHERE r.action='join') AS joining,
        count(r.id) FILTER (WHERE r.action='leave') AS leaving,
        count(r.id) FILTER (
            WHERE r.state IN ('new','assigned','in_progress')) AS unresolved,
        count(r.id) FILTER (
            WHERE r.state IN ('resolved','closed_no_response')) AS completed,
        count(r.id) AS requests
    FROM ministries m LEFT JOIN requests r
        ON m.duid=r.ministry_duid
        AND r.revision=1 AND r.state NOT IN ('cancelled','superseded')
        -- Not a request for a Member no longer in ParishSoft (#1217).
        AND (r.entity_kind<>'member' OR stewardship_member_source_status_v1(
            (SELECT source_id FROM source),r.entity_key,r.family_duid)='current')
    GROUP BY m.duid,m.name,m.active,m.in_campaign
), summary_filtered AS MATERIALIZED (
    SELECT * FROM summary WHERE
        ((filters->>'activity')='any' OR ((filters->>'activity')='active' AND active IS TRUE)
            OR ((filters->>'activity')='inactive' AND active IS FALSE)
            OR ((filters->>'activity')='unavailable' AND active IS NULL))
        AND (ministry_id::integer IS NOT NULL OR (filters->>'search')=''
            OR position(lower((filters->>'search')) IN lower(name))>0
            OR position((filters->>'search') IN duid::text)>0)
), named AS MATERIALIZED (
    SELECT r.*,m.name AS ministry_name,p.canonical::jsonb AS person,
        CASE WHEN r.entity_kind='proposed_member'
            THEN s.answers->'proposed_members'->r.entity_key ELSE NULL END AS proposed,
        coalesce(nullif(btrim(concat_ws(' ',
            CASE WHEN r.entity_kind='member' THEN p.canonical::jsonb->>'firstName'
                ELSE s.answers->'proposed_members'->r.entity_key->>'first_name' END,
            CASE WHEN r.entity_kind='member' THEN p.canonical::jsonb->>'middleName'
                ELSE s.answers->'proposed_members'->r.entity_key->>'middle_name' END,
            CASE WHEN r.entity_kind='member' THEN p.canonical::jsonb->>'lastName'
                ELSE s.answers->'proposed_members'->r.entity_key->>'last_name'
                END)),''),
            -- Only current Members and Members the Family added are listed
            -- (#1217), so a missing name is a gap in the data (#1216).
            'Name not recorded in ParishSoft') AS member_name
    FROM requests r JOIN summary_filtered m ON m.duid=r.ministry_duid
    CROSS JOIN source x
    JOIN stewardship_submission s ON s.id=r.submission_id
    LEFT JOIN stewardship_snapshot_member sm
        ON r.entity_kind='member' AND sm.snapshot_id=x.source_id
        AND sm.source_key=r.entity_key
    LEFT JOIN stewardship_source_member p ON p.id=sm.payload_id
        AND p.family_key=r.family_duid::text
    WHERE ministry_id::integer IS NOT NULL AND r.action=request_action
        AND ((filters->>'history'='all') OR (r.revision=1
            AND r.state NOT IN ('cancelled','superseded')))
        AND ((filters->>'state')='any' OR r.state=(filters->>'state')
            OR ((filters->>'state')='unresolved' AND r.state IN ('new','assigned','in_progress')))
        -- Days in the viewer's browser zone (#558), as in the information report.
        AND ((filters->>'start')='' OR r.submitted_at>=(SELECT
            stewardship_browser_day_start_v1((filters->>'start')::date,filters->>'zone')))
        AND ((filters->>'end')='' OR r.submitted_at<(SELECT
            stewardship_browser_day_start_v1((filters->>'end')::date+1,filters->>'zone')))
        -- Not a request for a Member no longer in ParishSoft (#1217).
        AND (r.entity_kind<>'member' OR stewardship_member_source_status_v1(
            x.source_id,r.entity_key,r.family_duid)='current')
), filtered AS MATERIALIZED (
    SELECT * FROM named WHERE (filters->>'search')=''
        OR position(lower((filters->>'search')) IN lower(member_name))>0
        OR (entity_kind='member' AND position((filters->>'search') IN entity_key)>0)
), page AS MATERIALIZED (
    -- A Member DUID sort lists Members the Family added on the form (no
    -- DUID yet) last in either direction (#960).
    SELECT *,row_number() OVER (ORDER BY
        CASE WHEN (filters->>'sort')='name' THEN lower(member_name) END,
        CASE WHEN (filters->>'sort')='name_desc' THEN lower(member_name) END DESC,
        CASE WHEN (filters->>'sort')='newest' THEN submitted_at END DESC,
        CASE WHEN (filters->>'sort')='oldest' THEN submitted_at END,
        CASE WHEN (filters->>'sort')='duid' AND entity_kind='member'
            THEN entity_key::bigint END NULLS LAST,
        CASE WHEN (filters->>'sort')='duid_desc' AND entity_kind='member'
            THEN entity_key::bigint END DESC NULLS LAST,id) AS ordinal
    FROM filtered ORDER BY ordinal
    LIMIT page_limit OFFSET page_offset
), detail AS (
    SELECT r.ordinal,r.id,r.ministry_duid,r.member_name,r.entity_kind,
        CASE WHEN r.entity_kind='member' THEN r.entity_key::bigint END AS member_duid,
        CASE WHEN r.entity_kind='proposed_member' THEN r.entity_key END AS proposed_id,
        r.action,r.state,r.outcome,r.submitted_at,
        r.revision=1 AS latest,
        -- Resolved in this statement so an export captures who held the work
        -- as of its data, not whoever holds that identity when it renders.
        (SELECT u.email FROM stewardship_portal_user u
            WHERE u.id=r.assignee_id) AS assignee,
        CASE WHEN r.action='leave' THEN (
            SELECT string_agg(DISTINCT p.canonical::jsonb->>'ministryRoleName',', '
                ORDER BY p.canonical::jsonb->>'ministryRoleName')
            FROM stewardship_snapshot_roster m
            JOIN stewardship_source_roster p ON p.id=m.payload_id
            WHERE m.snapshot_id=x.source_id AND r.person IS NOT NULL
                AND p.canonical::jsonb->>'member_key'=r.entity_key
                AND p.canonical::jsonb->>'ministry_key'=r.ministry_duid::text
                AND p.canonical::jsonb->'current'='true'::jsonb
        ) END AS current_role,
        CASE WHEN r.action='join' THEN coalesce(
            r.person->>'sex',r.proposed->>'gender') END AS gender,
        CASE WHEN r.action='join' AND
            pg_input_is_valid(coalesce(r.person->>'birthdate',r.proposed->>'birth_date'),'date')
            THEN CASE WHEN coalesce(r.person->>'birthdate',
                r.proposed->>'birth_date')::date<=x.report_date
                THEN extract(year FROM age(x.report_date,
                    coalesce(r.person->>'birthdate',r.proposed->>'birth_date')::date))::integer
                END END AS age,
        -- Leaders see published values, and the requesting Member's own on
        -- a standing request (#1591); Admins and Staff see operational ones.
        CASE WHEN r.action='join' THEN
            CASE WHEN NOT operational AND NOT r.consented AND coalesce(
                c.value->'publish_email','false'::jsonb)<>'true'::jsonb
                THEN 'not_published' ELSE 'available' END END AS email_visibility,
        CASE WHEN r.action='join' AND (operational OR r.consented
            OR c.value->'publish_email'='true'::jsonb)
            THEN CASE WHEN r.entity_kind='member' THEN c.value->'emails'
                ELSE jsonb_build_array(jsonb_build_object(
                    'value',r.proposed->>'email')) END END AS emails,
        CASE WHEN r.action='join' THEN
            CASE WHEN NOT operational AND NOT r.consented AND coalesce(
                c.value->'publish_phone','false'::jsonb)<>'true'::jsonb
                THEN 'not_published' ELSE 'available' END END AS phone_visibility,
        CASE WHEN r.action='join' AND (operational OR r.consented
            OR c.value->'publish_phone'='true'::jsonb)
            THEN CASE WHEN r.entity_kind='member' THEN c.value->'phones'
                ELSE jsonb_build_object('home',r.proposed->>'home_phone',
                    'mobile',r.proposed->>'mobile_phone',
                    'work',r.proposed->>'work_phone') END END AS phones,
        a.fields AS address
    FROM page r CROSS JOIN source x
    LEFT JOIN LATERAL (
        SELECT p.canonical::jsonb AS value FROM stewardship_snapshot_contact m
        JOIN stewardship_source_contact p ON p.id=m.payload_id
        WHERE r.action='join' AND r.person IS NOT NULL AND m.snapshot_id=x.source_id
            AND m.source_key='member:'||r.entity_key
    ) c ON true
    LEFT JOIN LATERAL (
        SELECT p.canonical::jsonb->'fields' AS fields
        FROM stewardship_snapshot_address m
        JOIN stewardship_source_address p ON p.id=m.payload_id
        WHERE r.action='join' AND (r.person IS NOT NULL OR r.proposed IS NOT NULL)
            AND m.snapshot_id=x.source_id
            AND m.source_key='family:'||r.family_duid::text||':primary'
    ) a ON true
), summary_page AS (
    SELECT * FROM summary_filtered ORDER BY
        CASE WHEN (filters->>'sort')='duid' THEN duid END,
        CASE WHEN (filters->>'sort')='duid_desc' THEN duid END DESC,
        CASE WHEN (filters->>'sort')='name_desc' THEN lower(name) END DESC,lower(name),duid
    LIMIT page_limit OFFSET CASE WHEN ministry_id::integer IS NULL
        THEN page_offset ELSE 0 END
)
SELECT CASE WHEN NOT z.values->'modules' OPERATOR(pg_catalog.?) 'ministry'
    THEN jsonb_build_object('disabled',true)
    WHEN x.id IS NULL THEN jsonb_build_object('unavailable',true)
    ELSE jsonb_build_object(
    'authorized',EXISTS(SELECT 1 FROM ministries),
    'authorization_scope',jsonb_build_object('capability','ministry_report',
        'operational',operational,'ministries',coalesce((SELECT jsonb_agg(duid ORDER BY duid)
            FROM ministries),'[]'::jsonb)),
    'metadata',jsonb_build_object('id',x.id,'name',x.name,'timezone',x.timezone,
        'source_id',x.source_id,'source_generation',x.source_generation,
        'source_as_of',x.source_as_of,'observed_at',x.observed_at,
        'report_date',x.report_date),
    'total',CASE WHEN ministry_id::integer IS NULL
        THEN (SELECT count(*) FROM summary_filtered)
        ELSE (SELECT count(*) FROM filtered) END,
    'summaries',coalesce((SELECT jsonb_agg(to_jsonb(p) ORDER BY
        CASE WHEN (filters->>'sort')='duid' THEN duid END,
        CASE WHEN (filters->>'sort')='duid_desc' THEN duid END DESC,
        CASE WHEN (filters->>'sort')='name_desc' THEN lower(name) END DESC,lower(name),duid)
        FROM summary_page p),'[]'::jsonb),
    'rows',coalesce((SELECT jsonb_agg(to_jsonb(d)-'ordinal' ORDER BY ordinal)
        FROM detail d),'[]'::jsonb)) END
FROM selected z LEFT JOIN source x ON true;
$$;

CREATE OR REPLACE FUNCTION public.stewardship_ministry_followup_v3(
    campaign_uuid uuid, filters jsonb, operational boolean, ministry_scope bigint[],
    viewer uuid, answers_mode text, answers_epoch uuid, request_uuid uuid DEFAULT NULL,
    page_limit integer DEFAULT NULL, page_offset integer DEFAULT 0
) RETURNS jsonb LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
WITH selected AS MATERIALIZED (
    SELECT c.id,cc.name,cc.timezone,cc.values,
        CASE WHEN c.state='archived' THEN cc.configuration_id
             ELSE sys.active_configuration_id END AS configuration_id,
        CASE WHEN c.state='archived' THEN k.source_snapshot_id
             ELSE sc.snapshot_id END AS source_id
    FROM stewardship_campaign c
    JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id
    CROSS JOIN stewardship_system_configuration sys
    LEFT JOIN stewardship_campaign_credentials k ON k.campaign_id=c.id
    LEFT JOIN stewardship_source_current sc ON sc.singleton
    WHERE c.id=campaign_uuid
), source AS MATERIALIZED (
    SELECT x.*,s.promoted_at AS source_as_of,statement_timestamp() AS observed_at
    FROM selected x JOIN stewardship_source_snapshot s ON s.id=x.source_id
    WHERE s.state='promoted' AND s.compacted_at IS NULL
        AND x.values->'modules' OPERATOR(pg_catalog.?) 'ministry'
), ministries AS MATERIALIZED (
    -- Widen before filtering, as the Ministry report does, so an unsupported
    -- configured ID cannot become an outage through predicate reordering.
    SELECT n.duid::bigint AS duid,
        coalesce(nullif(btrim(p.canonical::jsonb->>'name'),''),
            'Unavailable Ministry') AS name,
        n.in_campaign
    FROM source x
    -- The campaign's selections plus any Ministry it no longer selects that
    -- still has a current request (not cancelled or replaced) from this
    -- campaign (#342): removing a Ministry never hides answers already given;
    -- they are marked not in_campaign. A request for a Member no longer in
    -- ParishSoft (#1217) does not keep one listed (#1219), as it is never
    -- counted or listed under it.
    -- Staff and Administrators still get it where they list such requests:
    -- by id, and with the presence filters 'gone' and 'any'. An edited
    -- request (#1684) holds only its Ministry in force, the one the Edit
    -- carried it to (#2331).
    CROSS JOIN LATERAL (
        SELECT n.duid,true FROM jsonb_array_elements_text(x.values->'ministry_duids') n(duid)
        UNION
        SELECT DISTINCT d.duid::text,false
        FROM stewardship_submission s
        JOIN stewardship_ministry_request r ON r.submission_id=s.id
        JOIN stewardship_family_campaign f ON f.id=s.family_id
        CROSS JOIN LATERAL (VALUES (coalesce(r.reviewed_ministry_duid,r.ministry_duid))) d(duid)
        WHERE s.campaign_id=x.id AND s.mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch AND d.duid IS NOT NULL
          AND r.state NOT IN ('cancelled','superseded')
          AND NOT x.values->'ministry_duids' OPERATOR(pg_catalog.@>) to_jsonb(d.duid)
          AND (r.entity_kind<>'member'
              OR (operational AND (request_uuid IS NOT NULL
                  OR coalesce(filters->>'presence','current') IN ('gone','any')))
              OR stewardship_member_source_status_v1(
                  x.source_id,r.entity_key,f.family_duid)='current')
    ) n(duid,in_campaign)
    LEFT JOIN stewardship_snapshot_ministry m
        ON m.snapshot_id=x.source_id AND m.source_key=n.duid
    LEFT JOIN stewardship_source_ministry p ON p.id=m.payload_id
    WHERE n.duid::bigint BETWEEN 1 AND 2147483647
      AND (operational OR n.duid::bigint=ANY(ministry_scope::bigint[]))
), requests AS MATERIALIZED (
    -- A request is in the reader's scope by its Ministry in force: the one
    -- an Edit carried forward (#1684), else the Family's, so only that
    -- Ministry's leaders see it (Administrator, #2331).
    -- Its latest version is found across every request first, so scope
    -- never changes which version is latest. A Ministry outside the
    -- reader's scope is still named, from the same snapshot.
    SELECT q.*,
        coalesce(m.name,(SELECT coalesce(nullif(btrim(p.canonical::jsonb->>'name'),''),
                'Unavailable Ministry')
            FROM stewardship_snapshot_ministry sm
            JOIN stewardship_source_ministry p ON p.id=sm.payload_id
            WHERE sm.snapshot_id=x.source_id AND sm.source_key=q.ministry_duid::text),
            'Unavailable Ministry') AS ministry_name,
        coalesce(m.in_campaign,
            x.values->'ministry_duids' OPERATOR(pg_catalog.@>) to_jsonb(q.ministry_duid)) AS in_campaign,
        CASE WHEN q.reviewed_ministry_duid IS NOT NULL THEN coalesce(e.name,
            (SELECT coalesce(nullif(btrim(p.canonical::jsonb->>'name'),''),
                'Unavailable Ministry')
            FROM stewardship_snapshot_ministry sm
            JOIN stewardship_source_ministry p ON p.id=sm.payload_id
            WHERE sm.snapshot_id=x.source_id
              AND sm.source_key=q.reviewed_ministry_duid::text),
            'Unavailable Ministry') END AS reviewed_ministry_name
    FROM (
        SELECT r.*,s.submitted_at,f.family_duid,
            -- Each request that stands counts as the latest, whatever came
            -- after it, until it is withdrawn or replaced (#3325).
            -- One set aside with its ignored New Member never does, and gives
            -- no consent: it is history's until the Ignore is undone (#3307).
            CASE WHEN r.entity_kind='proposed_member'
                AND public.stewardship_ministry_request_set_aside_v1(r.id) THEN 1+row_number() OVER versions
                WHEN row_number() OVER versions=1
                OR public.stewardship_ministry_request_stands_v1(r.state,r.outcome,r.parish_added) THEN 1
                ELSE row_number() OVER versions END AS revision
        FROM source x
        JOIN stewardship_submission s ON s.campaign_id=x.id AND s.mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
        JOIN stewardship_ministry_request r ON r.submission_id=s.id
        JOIN stewardship_family_campaign f ON f.id=s.family_id
        WINDOW versions AS (PARTITION BY s.family_id,r.entity_kind,r.entity_key,
            r.ministry_duid ORDER BY s.family_version DESC,r.id)
    ) q CROSS JOIN source x
    LEFT JOIN ministries m ON m.duid=q.ministry_duid
    LEFT JOIN ministries e ON e.duid=q.reviewed_ministry_duid
    WHERE CASE WHEN q.reviewed_ministry_duid IS NULL THEN m.duid ELSE e.duid END
        IS NOT NULL
), named AS MATERIALIZED (
    -- A Member is named "Last, first" (UX conventions, "Family and Member
    -- names", #932), so the name sort orders by surname; the search also
    -- matches the given-name-first form shown before.
    SELECT r.*,coalesce(nullif(concat_ws(', ',
            nullif(stewardship_name_strip_v1(n.last_name),''),
            nullif(stewardship_name_strip_v1(n.first_name),'')),''),
            -- No name (NULL) for a Member the data no longer has in this
            -- Family: the page shows its ParishSoft status badge alone, and
            -- it sorts after the names (#1216). A present Member, or one the
            -- Family added, without a usable name reads as such.
            CASE WHEN r.entity_kind<>'member' OR p.id IS NOT NULL
                THEN 'Name not recorded in ParishSoft' END) AS member_name,
        coalesce(nullif(btrim(concat_ws(' ',n.first_name,n.last_name)),''),
            CASE WHEN r.entity_kind<>'member' OR p.id IS NOT NULL
                THEN 'Name not recorded in ParishSoft' END) AS member_search_name,
        -- "Cannot participate in any ministries" (#247) explains a leave.
        coalesce(s.answers#>ARRAY['service',
            CASE WHEN r.entity_kind='member' THEN 'members' ELSE 'proposed_members' END,
            r.entity_key,'cannot_serve']='true'::jsonb,false) AS cannot_serve,
        -- Whether ParishSoft still has the Member in this Family (#1217),
        -- worked out only for the rows the filters below keep; NULL for a
        -- Member the Family added on the form.
        CASE WHEN r.entity_kind='member' THEN stewardship_member_source_status_v1(
            x.source_id,r.entity_key,r.family_duid) END AS member_status
    FROM requests r CROSS JOIN source x
    JOIN stewardship_submission s ON s.id=r.submission_id
    LEFT JOIN stewardship_snapshot_member sm
        ON r.entity_kind='member' AND sm.snapshot_id=x.source_id
        AND sm.source_key=r.entity_key
    LEFT JOIN stewardship_source_member p ON p.id=sm.payload_id
        AND p.family_key=r.family_duid::text
    CROSS JOIN LATERAL (SELECT
        CASE WHEN r.entity_kind='member' THEN p.canonical::jsonb->>'firstName'
            ELSE s.answers->'proposed_members'->r.entity_key->>'first_name' END,
        CASE WHEN r.entity_kind='member' THEN p.canonical::jsonb->>'lastName'
            ELSE s.answers->'proposed_members'->r.entity_key->>'last_name' END
    ) n(first_name,last_name)
    WHERE CASE WHEN request_uuid IS NOT NULL THEN r.id=request_uuid ELSE
        ((filters->>'history')='all' OR (r.revision=1
            AND r.state NOT IN ('cancelled','superseded')))
        -- The Ministry filter finds a request under its Ministry in force
        -- only, as By Ministry counts it (#2331).
        AND ((filters->>'ministry')=''
            OR coalesce(r.reviewed_ministry_duid,r.ministry_duid)::text=(filters->>'ministry'))
        AND ((filters->>'action')='any' OR r.action=(filters->>'action'))
        AND ((filters->>'state')='any' OR r.state=(filters->>'state')
            OR ((filters->>'state')='unresolved'
                AND r.state IN ('new','assigned','in_progress')))
        AND ((filters->>'outcome')='any' OR r.outcome=(filters->>'outcome'))
        AND ((filters->>'assignee')='any'
            OR ((filters->>'assignee')='mine' AND r.assignee_id=viewer)
            OR ((filters->>'assignee')='unassigned' AND r.assignee_id IS NULL)
            OR r.assignee_id::text=(filters->>'assignee')) END
        -- A request for a Member no longer in ParishSoft (#1217) never
        -- reaches a Ministry leader, even by its own id. Staff and
        -- Administrators open one by id, list only those with the
        -- presence filter 'gone' (none by default), and every request
        -- with 'any' (Roster changes to enter). The standing is worked
        -- out last, only for rows the cheaper tests keep.
        AND CASE WHEN operational AND (request_uuid IS NOT NULL
                OR coalesce(filters->>'presence','current')='any') THEN true
            WHEN r.entity_kind<>'member'
                THEN NOT (operational AND request_uuid IS NULL
                    AND coalesce(filters->>'presence','current')='gone')
            ELSE (stewardship_member_source_status_v1(
                x.source_id,r.entity_key,r.family_duid)<>'current')
                =(operational AND request_uuid IS NULL
                    AND coalesce(filters->>'presence','current')='gone') END
), filtered AS MATERIALIZED (
    SELECT * FROM named WHERE request_uuid IS NOT NULL OR (filters->>'search')=''
        OR position(lower((filters->>'search')) IN lower(member_name))>0
        OR position(lower((filters->>'search')) IN lower(member_search_name))>0
        OR position(lower((filters->>'search')) IN lower(ministry_name))>0
        OR position(lower((filters->>'search')) IN lower(coalesce(reviewed_ministry_name,'')))>0
), page AS MATERIALIZED (
    SELECT *,row_number() OVER (ORDER BY
        CASE WHEN (filters->>'sort')='name' THEN lower(member_name) END,
        CASE WHEN (filters->>'sort')='ministry' THEN lower(ministry_name) END,
        CASE WHEN (filters->>'sort')='oldest' THEN submitted_at END,
        submitted_at DESC,id) AS ordinal
    FROM filtered ORDER BY ordinal LIMIT page_limit OFFSET page_offset
), detail AS (
    SELECT r.ordinal,r.id,r.version,r.ministry_duid,r.ministry_name,r.in_campaign,r.member_name,
        r.entity_kind,r.action,r.state,r.outcome,r.assignee_id,r.submitted_at,
        r.cannot_serve,r.member_status,
        r.reviewed_ministry_duid,r.reviewed_ministry_name,r.parish_added,r.added_in_place_of_id,
        r.resolved_at,r.resolution_source_id IS NOT NULL AS source_resolved,
        r.revision=1 AS latest,
        r.entity_kind='proposed_member'
            AND public.stewardship_ministry_request_set_aside_v1(r.id) AS set_aside,
        r.state IN ('new','assigned','in_progress') AS open,
        h.notes,h.email_contact_at,h.phone_contact_at,h.last_contact_at
    FROM page r LEFT JOIN LATERAL (
        SELECT (array_agg(v.notes ORDER BY c.depth,v.expected_version DESC))[1] AS notes,
            max(v.contact_at) FILTER (WHERE v.contact_channel='email') AS email_contact_at,
            max(v.contact_at) FILTER (WHERE v.contact_channel='phone') AS phone_contact_at,
            max(v.contact_at) AS last_contact_at
        FROM stewardship_ministry_workflow_chain_v1(r.id) c
        JOIN stewardship_ministry_revision v ON v.request_id=c.request_id
    ) h ON true
)
SELECT CASE WHEN NOT z.values->'modules' OPERATOR(pg_catalog.?) 'ministry'
    THEN jsonb_build_object('disabled',true)
    WHEN x.id IS NULL THEN jsonb_build_object('unavailable',true)
    ELSE jsonb_build_object(
    'authorized',EXISTS(SELECT 1 FROM ministries),
    'metadata',jsonb_build_object('id',x.id,'name',x.name,'timezone',x.timezone,
        'source_as_of',x.source_as_of,'observed_at',x.observed_at),
    'ministries',coalesce((SELECT jsonb_agg(jsonb_build_object('duid',duid,'name',name,'in_campaign',in_campaign)
        ORDER BY lower(name),duid) FROM ministries),'[]'::jsonb),
    'total',(SELECT count(*) FROM filtered),
    'rows',coalesce((SELECT jsonb_agg(to_jsonb(d)-'ordinal' ORDER BY ordinal)
        FROM detail d),'[]'::jsonb)) END
FROM selected z LEFT JOIN source x ON true;
$$;

CREATE OR REPLACE FUNCTION public.stewardship_ministry_packet_v2(
    campaign_uuid uuid, selection bigint[], include_history boolean,
    operational boolean, ministry_scope bigint[], answers_mode text, answers_epoch uuid
) RETURNS jsonb LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
WITH selected AS MATERIALIZED (
    SELECT c.id,cc.name,cc.timezone,cc.values,cc.start_date,cc.end_date,
        CASE WHEN c.state='archived' THEN cc.configuration_id
             ELSE sys.active_configuration_id END AS configuration_id,
        CASE WHEN c.state='archived' THEN k.source_snapshot_id
             ELSE sc.snapshot_id END AS source_id
    FROM stewardship_campaign c
    JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id
    CROSS JOIN stewardship_system_configuration sys
    LEFT JOIN stewardship_campaign_credentials k ON k.campaign_id=c.id
    LEFT JOIN stewardship_source_current sc ON sc.singleton
    WHERE c.id=campaign_uuid
), source AS MATERIALIZED (
    SELECT x.*,s.generation AS source_generation,s.promoted_at AS source_as_of,
        statement_timestamp() AS observed_at
    FROM selected x JOIN stewardship_source_snapshot s ON s.id=x.source_id
    WHERE s.state='promoted' AND s.compacted_at IS NULL
        AND x.values->'modules' OPERATOR(pg_catalog.?) 'ministry'
), scoped AS MATERIALIZED (
    -- Widen before filtering, as the Ministry report does, so an unsupported
    -- configured ID cannot become an outage through predicate reordering.
    SELECT n.duid::bigint AS duid,n.in_campaign FROM source x
    -- The campaign's selections plus any Ministry it no longer selects that
    -- still has a current request (not cancelled or replaced) from this
    -- campaign (#342): removing a Ministry never hides answers already given;
    -- they are marked not in_campaign. A request for a Member no longer in
    -- ParishSoft (#1217) does not keep one listed (#1219), as it is never
    -- counted or listed under it. A request edited into another Ministry
    -- (#1684) holds only that one, its Ministry in force (#2331).
    CROSS JOIN LATERAL (
        SELECT n.duid,true FROM jsonb_array_elements_text(x.values->'ministry_duids') n(duid)
        UNION
        SELECT DISTINCT d.duid::text,false
        FROM stewardship_submission s
        JOIN stewardship_ministry_request r ON r.submission_id=s.id
        JOIN stewardship_family_campaign f ON f.id=s.family_id
        CROSS JOIN LATERAL (VALUES (coalesce(r.reviewed_ministry_duid,r.ministry_duid))) d(duid)
        WHERE s.campaign_id=x.id AND s.mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch AND d.duid IS NOT NULL
          AND r.state NOT IN ('cancelled','superseded')
          -- Nor does one set aside with its ignored New Member (#3307).
          AND NOT (r.entity_kind='proposed_member'
              AND public.stewardship_ministry_request_set_aside_v1(r.id))
          AND NOT x.values->'ministry_duids' OPERATOR(pg_catalog.@>) to_jsonb(d.duid)
          AND (r.entity_kind<>'member'
              OR stewardship_member_source_status_v1(
                  x.source_id,r.entity_key,f.family_duid)='current')
    ) n(duid,in_campaign)
    WHERE n.duid::bigint BETWEEN 1 AND 2147483647
      AND (operational OR n.duid::bigint=ANY(ministry_scope::bigint[]))
), chairs AS MATERIALIZED (
    -- One pass over the snapshot roster for every Ministry at once. This runs
    -- inside the capture trigger while it holds the shared work lock, so a
    -- per-Ministry rescan would stall Staff follow-up for a parish-wide packet.
    -- Names only, from current roster evidence: an ASCII Chairperson role held
    -- by an active Member. Listing a name needs no contact or login.
    SELECT role.ministry_key,
        jsonb_agg(role.name ORDER BY lower(role.name),role.name) AS names
    FROM (SELECT DISTINCT rp.ministry_key,
            btrim(concat_ws(' ',mp.canonical::jsonb->>'firstName',
                mp.canonical::jsonb->>'lastName')) AS name
        FROM source x
        JOIN stewardship_snapshot_roster rm ON rm.snapshot_id=x.source_id
        JOIN stewardship_source_roster rp ON rp.id=rm.payload_id
        CROSS JOIN LATERAL (SELECT rp.canonical::jsonb AS payload) r
        JOIN stewardship_snapshot_member sm ON sm.snapshot_id=x.source_id
            AND sm.source_key=rp.member_key
        JOIN stewardship_source_member mp ON mp.id=sm.payload_id
        WHERE r.payload->'current'='true'::jsonb
            AND mp.canonical::jsonb->'active'='true'::jsonb
            AND (r.payload->>'ministryRoleName') ~ '^[ -~]+$'
            AND lower(r.payload->>'ministryRoleName')='chairperson'
    ) role WHERE role.name<>'' GROUP BY role.ministry_key
), ministries AS MATERIALIZED (
    SELECT d.duid,d.in_campaign,
        coalesce(nullif(btrim(p.canonical::jsonb->>'name'),''),
            'Unavailable Ministry') AS name,
        coalesce(c.names,'[]'::jsonb) AS chairs
    FROM scoped d CROSS JOIN source x
    LEFT JOIN stewardship_snapshot_ministry m
        ON m.snapshot_id=x.source_id AND m.source_key=d.duid::text
    LEFT JOIN stewardship_source_ministry p ON p.id=m.payload_id
    LEFT JOIN chairs c ON c.ministry_key=d.duid::text
    WHERE selection IS NULL OR d.duid=ANY(selection::bigint[])
), answered AS MATERIALIZED (
    -- Each Member's current answer to cannot participate in any ministries
    -- (physical limitations): the one in the Family's latest live
    -- submission that answers it for that Member (lists them under
    -- 'service'). A Member so answered shares no unpublished contact with
    -- leaders on any of their requests, current or history, until a later
    -- submission answers it for them without the box (Administrator,
    -- #1591). A submission that leaves the Member out (reported moved out or
    -- deceased) does not clear it; a Member never answered is not hidden.
    -- Only an entry whose box is a JSON boolean is an answer, so a
    -- malformed one (which the guards refuse) cannot clear the box.
    -- A Member the Family added and the ParishSoft Member a refresh linked
    -- them to (stewardship_added_member_link, #1670) are one person, so a
    -- checked box as either key's current answer also withholds the other
    -- key's requests. The link only ever adds a checked box: it never lets
    -- a request share that would not share without it, so a link the
    -- evidence got wrong can only hide more.
    -- One sort over the campaign's live submissions of Families with a
    -- request here, joined by Member, not a lookup per request.
    SELECT v.family_id,o.kind,o.key,bool_or(v.cannot_serve) AS cannot_serve FROM (
    SELECT DISTINCT ON (s.family_id,g.kind,e.key) s.family_id,g.kind,e.key,
        e.value->'cannot_serve'='true'::jsonb AS cannot_serve
    FROM source x JOIN stewardship_submission s
        ON s.campaign_id=x.id AND s.mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
    CROSS JOIN LATERAL (VALUES ('member','members'),
        ('proposed_member','proposed_members')) g(kind,grp)
    CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(
        s.answers->'service'->g.grp)='object'
        THEN s.answers->'service'->g.grp END) e
    WHERE jsonb_typeof(e.value->'cannot_serve')='boolean'
        AND s.family_id IN (SELECT q.family_id FROM stewardship_submission q
        JOIN stewardship_ministry_request r ON r.submission_id=q.id
        JOIN ministries m ON m.duid IN (r.ministry_duid,r.reviewed_ministry_duid)
        WHERE q.campaign_id=x.id AND q.mode=answers_mode AND q.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch)
    ORDER BY s.family_id,g.kind,e.key,s.family_version DESC
    ) v
    LEFT JOIN stewardship_added_member_link l ON l.family_id=v.family_id
        AND ((v.kind='member' AND l.member_key=v.key)
            OR (v.kind='proposed_member' AND l.proposed_key=v.key))
    CROSS JOIN LATERAL (VALUES (v.kind,v.key),
        (CASE v.kind WHEN 'member' THEN 'proposed_member' ELSE 'member' END,
            CASE v.kind WHEN 'member' THEN l.proposed_key::text
                ELSE l.member_key::text END)) o(kind,key)
    WHERE o.key IS NOT NULL
    GROUP BY v.family_id,o.kind,o.key
), requests AS MATERIALIZED (
    -- A request is listed, with its contact details, only under its current
    -- Ministry (#1718): the one an Edit carried forward (#1684), whose
    -- leaders now decide it, else the Family's. The versions are numbered
    -- over whole chains (every version of a Member's requests to one Family
    -- Ministry) before scope applies, so the reader's scope never changes
    -- which version is latest.
    SELECT q.* FROM (
        SELECT r.id,r.entity_kind,r.entity_key,
            coalesce(r.reviewed_ministry_duid,r.ministry_duid) AS ministry_duid,
            r.action,r.state,r.outcome,r.submission_id,s.submitted_at,f.family_duid,
            -- Each request that stands counts as the latest, whatever came
            -- after it, until it is withdrawn or replaced (#3325).
            -- One set aside with its ignored New Member never does, and gives
            -- no consent: it is history's until the Ignore is undone (#3307).
            CASE WHEN r.entity_kind='proposed_member'
                AND public.stewardship_ministry_request_set_aside_v1(r.id) THEN 1+row_number() OVER versions
                WHEN row_number() OVER versions=1
                OR public.stewardship_ministry_request_stands_v1(r.state,r.outcome,r.parish_added) THEN 1
                ELSE row_number() OVER versions END AS revision
        FROM source x
        JOIN stewardship_submission s ON s.campaign_id=x.id AND s.mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
        JOIN stewardship_ministry_request r ON r.submission_id=s.id
        JOIN stewardship_family_campaign f ON f.id=s.family_id
        -- Only whole chains a scoped Ministry holds, as the Family's or an
        -- Edit's, are read; the subquery names the campaign by its
        -- parameter, so it runs once rather than per row.
        WHERE r.ministry_duid IN (SELECT duid FROM ministries)
           OR (s.family_id,r.entity_kind,r.entity_key,r.ministry_duid) IN (
               SELECT es.family_id,e.entity_kind,e.entity_key,e.ministry_duid
               FROM stewardship_submission es
               JOIN stewardship_ministry_request e ON e.submission_id=es.id
               WHERE es.campaign_id=campaign_uuid AND es.mode=answers_mode AND es.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
                 AND e.reviewed_ministry_duid IN (SELECT duid FROM ministries))
        WINDOW versions AS (PARTITION BY s.family_id,r.entity_kind,r.entity_key,
            r.ministry_duid ORDER BY s.family_version DESC,r.id)
    ) q JOIN ministries m ON m.duid=q.ministry_duid
), latest AS MATERIALIZED (
    SELECT r.*,p.canonical::jsonb AS person,
        -- A standing request (this is its latest version) is its Member's
        -- consent to be contacted about it by the Ministry's leaders
        -- (#1591); a withdrawn one is not. Nor is any request of a Member
        -- whose current answer ('answered') is cannot participate in any
        -- ministries (physical limitations): those follow the publish
        -- flags (Administrator, #1591), whatever the roster holds. A
        -- Testing request is no one's consent (#3151, above).
        r.state NOT IN ('cancelled','superseded') AND a.cannot_serve IS NOT TRUE
            AND answers_mode='live'
            AS consented,
        CASE WHEN r.entity_kind='proposed_member'
            THEN s.answers->'proposed_members'->r.entity_key END AS proposed
    FROM requests r CROSS JOIN source x
    JOIN stewardship_submission s ON s.id=r.submission_id
    LEFT JOIN answered a ON a.family_id=s.family_id
        AND a.kind=r.entity_kind AND a.key=r.entity_key
    LEFT JOIN stewardship_snapshot_member sm
        ON r.entity_kind='member' AND sm.snapshot_id=x.source_id
        AND sm.source_key=r.entity_key
    LEFT JOIN stewardship_source_member p ON p.id=sm.payload_id
        AND p.family_key=r.family_duid::text
    WHERE r.revision=1
        AND (include_history OR r.state IN ('new','assigned','in_progress'))
        -- Not a request for a Member no longer in ParishSoft (#1217).
        AND (r.entity_kind<>'member' OR stewardship_member_source_status_v1(
            x.source_id,r.entity_key,r.family_duid)='current')
), detail AS (
    SELECT r.id,r.ministry_duid,r.entity_kind,r.action,r.state,r.outcome,
        r.submitted_at,
        coalesce(nullif(btrim(concat_ws(' ',
            coalesce(r.person->>'firstName',r.proposed->>'first_name'),
            coalesce(r.person->>'lastName',r.proposed->>'last_name'))),''),
            -- Only current Members and Members the Family added are listed
            -- (#1217), so a missing name is a gap in the data (#1216).
            'Name not recorded in ParishSoft') AS member_name,
        CASE WHEN r.entity_kind='member' THEN r.entity_key::bigint END AS member_duid,
        CASE WHEN r.entity_kind='proposed_member' THEN r.entity_key END AS proposed_id,
        -- Leaders see published values, and the requesting Member's own on
        -- a standing request (#1591); Admins and Staff see operational ones.
        CASE WHEN NOT operational AND NOT r.consented AND coalesce(
            c.value->'publish_email','false'::jsonb)<>'true'::jsonb
            THEN 'not_published' ELSE 'available' END AS email_visibility,
        CASE WHEN operational OR r.consented
            OR c.value->'publish_email'='true'::jsonb
            THEN CASE WHEN r.entity_kind='member' THEN c.value->'emails'
                ELSE jsonb_build_array(jsonb_build_object(
                    'value',r.proposed->>'email')) END END AS emails,
        CASE WHEN NOT operational AND NOT r.consented AND coalesce(
            c.value->'publish_phone','false'::jsonb)<>'true'::jsonb
            THEN 'not_published' ELSE 'available' END AS phone_visibility,
        CASE WHEN operational OR r.consented
            OR c.value->'publish_phone'='true'::jsonb
            THEN CASE WHEN r.entity_kind='member' THEN c.value->'phones'
                ELSE jsonb_build_object('home',r.proposed->>'home_phone',
                    'mobile',r.proposed->>'mobile_phone',
                    'work',r.proposed->>'work_phone') END END AS phones,
        h.email_contact_at,h.phone_contact_at,
        CASE WHEN r.outcome='other' THEN h.notes END AS notes
    FROM latest r CROSS JOIN source x
    LEFT JOIN LATERAL (
        SELECT p.canonical::jsonb AS value FROM stewardship_snapshot_contact m
        JOIN stewardship_source_contact p ON p.id=m.payload_id
        WHERE r.person IS NOT NULL AND m.snapshot_id=x.source_id
            AND m.source_key='member:'||r.entity_key
    ) c ON true
    LEFT JOIN LATERAL (
        SELECT (array_agg(v.notes ORDER BY w.depth,v.expected_version DESC))[1] AS notes,
            max(v.contact_at) FILTER (WHERE v.contact_channel='email') AS email_contact_at,
            max(v.contact_at) FILTER (WHERE v.contact_channel='phone') AS phone_contact_at
        FROM stewardship_ministry_workflow_chain_v1(r.id) w
        JOIN stewardship_ministry_revision v ON v.request_id=w.request_id
    ) h ON true
)
SELECT CASE WHEN NOT z.values->'modules' OPERATOR(pg_catalog.?) 'ministry'
    THEN jsonb_build_object('disabled',true)
    WHEN x.id IS NULL THEN jsonb_build_object('unavailable',true)
    ELSE jsonb_build_object(
    'authorized',EXISTS(SELECT 1 FROM scoped),
    'authorization_scope',jsonb_build_object('capability','ministry_report',
        'operational',operational,'ministries',coalesce((SELECT jsonb_agg(duid ORDER BY duid)
            FROM scoped),'[]'::jsonb)),
    'metadata',jsonb_build_object('id',x.id,'name',x.name,'timezone',x.timezone,
        'source_id',x.source_id,'source_generation',x.source_generation,
        'source_as_of',x.source_as_of,'observed_at',x.observed_at,
        'start_date',x.start_date,'end_date',x.end_date,
        -- Captured raw: the one campaign-year rule lives in the application
        -- and reads the label, then the financial period, then the start date.
        'year_label',x.values->>'year_label','financial',x.values->'financial'),
    'total',(SELECT count(*) FROM detail),
    -- An empty selected Ministry still gets its section: a packet with a
    -- missing page would read as "nothing to do" for the wrong reason.
    'sections',coalesce((SELECT jsonb_agg(jsonb_build_object(
            'duid',m.duid,'name',m.name,'chairs',m.chairs,'in_campaign',m.in_campaign,
            'rows',coalesce((SELECT jsonb_agg(to_jsonb(d)-'ministry_duid'
                ORDER BY lower(d.member_name),d.member_name,d.action,d.id)
                FROM detail d WHERE d.ministry_duid=m.duid),'[]'::jsonb))
        ORDER BY lower(m.name),m.duid) FROM ministries m),'[]'::jsonb)) END
FROM selected z LEFT JOIN source x ON true;
$$;

CREATE OR REPLACE FUNCTION public.stewardship_ministry_report_v5(
    campaign_uuid uuid, filters jsonb, operational boolean, ministry_scope bigint[],
    answers_mode text, answers_epoch uuid,
    ministry_id integer DEFAULT NULL, request_action text DEFAULT 'join',
    page_limit integer DEFAULT NULL, page_offset integer DEFAULT 0
) RETURNS jsonb LANGUAGE sql STABLE
-- JIT compilation costs seconds per call at parish size and saves nothing
-- here, as in the directory report. search_path stays first so the proconfig
-- order matches an ALTER FUNCTION ... SET jit TO off on an installed database.
SET search_path TO pg_catalog,public,pg_temp
SET jit TO off AS $$
WITH selected AS MATERIALIZED (
    SELECT c.id,cc.name,cc.timezone,cc.values,
        CASE WHEN c.state='archived' THEN cc.configuration_id
             ELSE sys.active_configuration_id END AS configuration_id,
        CASE WHEN c.state='archived' THEN k.source_snapshot_id
             ELSE sc.snapshot_id END AS source_id
    FROM stewardship_campaign c
    JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id
    CROSS JOIN stewardship_system_configuration sys
    LEFT JOIN stewardship_campaign_credentials k ON k.campaign_id=c.id
    LEFT JOIN stewardship_source_current sc ON sc.singleton
    WHERE c.id=campaign_uuid
), source AS MATERIALIZED (
    SELECT x.*,s.organization_id,s.generation AS source_generation,
        s.promoted_at AS source_as_of,statement_timestamp() AS observed_at,
        (statement_timestamp() AT TIME ZONE stewardship_timezone_name_v1(x.timezone))::date AS report_date
    FROM selected x JOIN stewardship_source_snapshot s ON s.id=x.source_id
    WHERE s.state='promoted' AND s.compacted_at IS NULL
        AND x.values->'modules' OPERATOR(pg_catalog.?) 'ministry'
), ministries AS MATERIALIZED (
    -- Configuration permits signed-64-bit IDs; source/requests accept only
    -- positive signed-32-bit DUIDs. Widen casts before filtering so planner
    -- predicate reordering cannot turn an unsupported draft ID into an outage.
    SELECT n.duid::bigint AS duid,
        coalesce(nullif(btrim(p.canonical::jsonb->>'name'),''),
            'Unavailable Ministry') AS name,
        -- Whether ParishSoft still lists the Ministry (true) or not (NULL);
        -- there is no local inactive override any more (#1267).
        CASE WHEN p.canonical::jsonb->'catalog_present'='true'::jsonb
            THEN true ELSE NULL END AS active,
        n.in_campaign
    FROM source x
    -- The campaign's selections plus any Ministry it no longer selects that
    -- still has a current request (not cancelled or replaced) from this
    -- campaign (#342): removing a Ministry never hides answers already given;
    -- they are marked not in_campaign. A request for a Member no longer in
    -- ParishSoft (#1217) does not keep one listed (#1219), as it is never
    -- counted or listed under it. A request edited into another Ministry
    -- (#1684) holds only that one, its Ministry in force (#2331).
    CROSS JOIN LATERAL (
        SELECT n.duid,true FROM jsonb_array_elements_text(x.values->'ministry_duids') n(duid)
        UNION
        SELECT DISTINCT d.duid::text,false
        FROM stewardship_submission s
        JOIN stewardship_ministry_request r ON r.submission_id=s.id
        JOIN stewardship_family_campaign f ON f.id=s.family_id
        CROSS JOIN LATERAL (VALUES (coalesce(r.reviewed_ministry_duid,r.ministry_duid))) d(duid)
        WHERE s.campaign_id=x.id AND s.mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch AND d.duid IS NOT NULL
          AND r.state NOT IN ('cancelled','superseded')
          -- Nor does one set aside with its ignored New Member (#3307).
          AND NOT (r.entity_kind='proposed_member'
              AND public.stewardship_ministry_request_set_aside_v1(r.id))
          AND NOT x.values->'ministry_duids' OPERATOR(pg_catalog.@>) to_jsonb(d.duid)
          AND (r.entity_kind<>'member'
              OR stewardship_member_source_status_v1(
                  x.source_id,r.entity_key,f.family_duid)='current')
    ) n(duid,in_campaign)
    LEFT JOIN stewardship_snapshot_ministry m
        ON m.snapshot_id=x.source_id AND m.source_key=n.duid
    LEFT JOIN stewardship_source_ministry p ON p.id=m.payload_id
    WHERE n.duid::bigint BETWEEN 1 AND 2147483647
      AND (operational OR n.duid::bigint=ANY(ministry_scope::bigint[]))
      AND (ministry_id::integer IS NULL OR n.duid::bigint=ministry_id)
), answered AS MATERIALIZED (
    -- Each Member's current answer to cannot participate in any ministries
    -- (physical limitations): the one in the Family's latest live
    -- submission that answers it for that Member (lists them under
    -- 'service'). A Member so answered shares no unpublished contact with
    -- leaders on any of their requests, current or history, until a later
    -- submission answers it for them without the box (Administrator,
    -- #1591). A submission that leaves the Member out (reported moved out or
    -- deceased) does not clear it; a Member never answered is not hidden.
    -- Only an entry whose box is a JSON boolean is an answer, so a
    -- malformed one (which the guards refuse) cannot clear the box.
    -- A Member the Family added and the ParishSoft Member a refresh linked
    -- them to (stewardship_added_member_link, #1670) are one person, so a
    -- checked box as either key's current answer also withholds the other
    -- key's requests. The link only ever adds a checked box: it never lets
    -- a request share that would not share without it, so a link the
    -- evidence got wrong can only hide more.
    -- One sort over the campaign's live submissions of Families with a
    -- request here, joined by Member, not a lookup per request.
    SELECT v.family_id,o.kind,o.key,bool_or(v.cannot_serve) AS cannot_serve FROM (
    SELECT DISTINCT ON (s.family_id,g.kind,e.key) s.family_id,g.kind,e.key,
        e.value->'cannot_serve'='true'::jsonb AS cannot_serve
    FROM source x JOIN stewardship_submission s
        ON s.campaign_id=x.id AND s.mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
    CROSS JOIN LATERAL (VALUES ('member','members'),
        ('proposed_member','proposed_members')) g(kind,grp)
    CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(
        s.answers->'service'->g.grp)='object'
        THEN s.answers->'service'->g.grp END) e
    WHERE jsonb_typeof(e.value->'cannot_serve')='boolean'
        AND s.family_id IN (SELECT q.family_id FROM stewardship_submission q
        JOIN stewardship_ministry_request r ON r.submission_id=q.id
        JOIN ministries m ON m.duid IN (r.ministry_duid,r.reviewed_ministry_duid)
        WHERE q.campaign_id=x.id AND q.mode=answers_mode AND q.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch)
    ORDER BY s.family_id,g.kind,e.key,s.family_version DESC
    ) v
    LEFT JOIN stewardship_added_member_link l ON l.family_id=v.family_id
        AND ((v.kind='member' AND l.member_key=v.key)
            OR (v.kind='proposed_member' AND l.proposed_key=v.key))
    CROSS JOIN LATERAL (VALUES (v.kind,v.key),
        (CASE v.kind WHEN 'member' THEN 'proposed_member' ELSE 'member' END,
            CASE v.kind WHEN 'member' THEN l.proposed_key::text
                ELSE l.member_key::text END)) o(kind,key)
    WHERE o.key IS NOT NULL
    GROUP BY v.family_id,o.kind,o.key
), requests AS MATERIALIZED (
    -- ministry_duid is the request's current Ministry (#1718): the one an
    -- Edit carried forward (#1684), whose leaders now decide it, else the
    -- Family's (family_ministry_duid). Versions and consent are found over
    -- whole chains (every version of a Member's
    -- requests to one Family Ministry) before scope applies, so the
    -- reader's scope never changes either.
    SELECT q.*,
        -- Whether a latest request of the Member to this Ministry stands (is
        -- not withdrawn), listed under the same current Ministry: below.
        q.may_consent AND bool_or(q.revision=1 AND q.state NOT IN ('cancelled','superseded'))
            OVER (PARTITION BY q.family_duid,q.entity_kind,q.entity_key,
                q.family_ministry_duid,q.ministry_duid) AS consented
    FROM (
        SELECT r.id,r.entity_kind,r.entity_key,
            coalesce(r.reviewed_ministry_duid,r.ministry_duid) AS ministry_duid,
            r.ministry_duid AS family_ministry_duid,r.action,r.state,
            r.outcome,r.assignee_id,s.submitted_at,s.family_version,f.family_duid,s.id AS submission_id,
            -- Each request that stands counts as the latest, whatever came
            -- after it, until it is withdrawn or replaced (#3325).
            -- One set aside with its ignored New Member never does, and gives
            -- no consent: it is history's until the Ignore is undone (#3307).
            CASE WHEN r.entity_kind='proposed_member'
                AND public.stewardship_ministry_request_set_aside_v1(r.id) THEN 1+row_number() OVER versions
                WHEN row_number() OVER versions=1
                OR public.stewardship_ministry_request_stands_v1(r.state,r.outcome,r.parish_added) THEN 1
                ELSE row_number() OVER versions END AS revision,
            -- Whether the Member's latest request to this Ministry stands (is
            -- not withdrawn): their consent to be contacted about it by the
            -- leaders of its current Ministry (#1591, #1718). Every version
            -- of it listed under that same Ministry follows the latest, as a
            -- leave request's details do; an earlier version listed under
            -- the Family's Ministry after an Edit carried the latest
            -- elsewhere is not consent to that Ministry's leaders, who no
            -- longer decide it. No request of a Member whose current answer
            -- ('answered') is cannot participate in any ministries (physical
            -- limitations) is consent (Administrator, #1591), whatever the
            -- roster holds; the packet reads the same. A Testing request is
            -- no one's consent (#3151, above).
            a.cannot_serve IS NOT TRUE AND answers_mode='live' AS may_consent
        FROM source x
        JOIN stewardship_submission s ON s.campaign_id=x.id AND s.mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
        JOIN stewardship_ministry_request r ON r.submission_id=s.id
        JOIN stewardship_family_campaign f ON f.id=s.family_id
        LEFT JOIN answered a ON a.family_id=s.family_id
            AND a.kind=r.entity_kind AND a.key=r.entity_key
        -- Only whole chains a scoped Ministry holds, as the Family's or an
        -- Edit's, are read; the subquery names the campaign by its
        -- parameter, so it runs once rather than per row.
        WHERE r.ministry_duid IN (SELECT duid FROM ministries)
           OR (s.family_id,r.entity_kind,r.entity_key,r.ministry_duid) IN (
               SELECT es.family_id,e.entity_kind,e.entity_key,e.ministry_duid
               FROM stewardship_submission es
               JOIN stewardship_ministry_request e ON e.submission_id=es.id
               WHERE es.campaign_id=campaign_uuid AND es.mode=answers_mode AND es.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch
                 AND e.reviewed_ministry_duid IN (SELECT duid FROM ministries))
        WINDOW versions AS (PARTITION BY s.family_id,r.entity_kind,r.entity_key,
            r.ministry_duid ORDER BY s.family_version DESC,r.id)
    ) q WHERE EXISTS (SELECT 1 FROM ministries m
        WHERE m.duid IN (q.ministry_duid,q.family_ministry_duid))
), summary AS MATERIALIZED (
    -- An edited request (#1684) counts under its Ministry in force only,
    -- where its rows and contact details are listed (named, below) and
    -- the follow-up selection's Ministry filter finds it, so each count
    -- link lists exactly what it counts (Administrator, #2331).
    SELECT m.*,
        count(r.id) FILTER (WHERE r.action='join') AS joining,
        count(r.id) FILTER (WHERE r.action='leave') AS leaving,
        count(r.id) FILTER (
            WHERE r.state IN ('new','assigned','in_progress')) AS unresolved,
        count(r.id) FILTER (
            WHERE r.state IN ('resolved','closed_no_response')) AS completed,
        count(r.id) AS requests
    FROM ministries m LEFT JOIN requests r
        ON m.duid=r.ministry_duid
        AND r.revision=1 AND r.state NOT IN ('cancelled','superseded')
        -- Not a request for a Member no longer in ParishSoft (#1217).
        AND (r.entity_kind<>'member' OR stewardship_member_source_status_v1(
            (SELECT source_id FROM source),r.entity_key,r.family_duid)='current')
    GROUP BY m.duid,m.name,m.active,m.in_campaign
), summary_filtered AS MATERIALIZED (
    SELECT * FROM summary WHERE
        ((filters->>'activity')='any' OR ((filters->>'activity')='active' AND active IS TRUE)
            OR ((filters->>'activity')='inactive' AND active IS FALSE)
            OR ((filters->>'activity')='unavailable' AND active IS NULL))
        AND (ministry_id::integer IS NOT NULL OR (filters->>'search')=''
            OR position(lower((filters->>'search')) IN lower(name))>0
            OR position((filters->>'search') IN duid::text)>0)
), named AS MATERIALIZED (
    SELECT r.*,m.name AS ministry_name,p.canonical::jsonb AS person,
        CASE WHEN r.entity_kind='proposed_member'
            THEN s.answers->'proposed_members'->r.entity_key ELSE NULL END AS proposed,
        coalesce(nullif(btrim(concat_ws(' ',
            CASE WHEN r.entity_kind='member' THEN p.canonical::jsonb->>'firstName'
                ELSE s.answers->'proposed_members'->r.entity_key->>'first_name' END,
            CASE WHEN r.entity_kind='member' THEN p.canonical::jsonb->>'middleName'
                ELSE s.answers->'proposed_members'->r.entity_key->>'middle_name' END,
            CASE WHEN r.entity_kind='member' THEN p.canonical::jsonb->>'lastName'
                ELSE s.answers->'proposed_members'->r.entity_key->>'last_name'
                END)),''),
            -- Only current Members and Members the Family added are listed
            -- (#1217), so a missing name is a gap in the data (#1216).
            'Name not recorded in ParishSoft') AS member_name
    FROM requests r JOIN summary_filtered m ON m.duid=r.ministry_duid
    CROSS JOIN source x
    JOIN stewardship_submission s ON s.id=r.submission_id
    LEFT JOIN stewardship_snapshot_member sm
        ON r.entity_kind='member' AND sm.snapshot_id=x.source_id
        AND sm.source_key=r.entity_key
    LEFT JOIN stewardship_source_member p ON p.id=sm.payload_id
        AND p.family_key=r.family_duid::text
    WHERE ministry_id::integer IS NOT NULL AND r.action=request_action
        AND ((filters->>'history'='all') OR (r.revision=1
            AND r.state NOT IN ('cancelled','superseded')))
        AND ((filters->>'state')='any' OR r.state=(filters->>'state')
            OR ((filters->>'state')='unresolved' AND r.state IN ('new','assigned','in_progress')))
        -- Days in the viewer's browser zone (#558), as in the information report.
        AND ((filters->>'start')='' OR r.submitted_at>=(SELECT
            stewardship_browser_day_start_v1((filters->>'start')::date,filters->>'zone')))
        AND ((filters->>'end')='' OR r.submitted_at<(SELECT
            stewardship_browser_day_start_v1((filters->>'end')::date+1,filters->>'zone')))
        -- Not a request for a Member no longer in ParishSoft (#1217).
        AND (r.entity_kind<>'member' OR stewardship_member_source_status_v1(
            x.source_id,r.entity_key,r.family_duid)='current')
), filtered AS MATERIALIZED (
    SELECT * FROM named WHERE (filters->>'search')=''
        OR position(lower((filters->>'search')) IN lower(member_name))>0
        OR (entity_kind='member' AND position((filters->>'search') IN entity_key)>0)
), page AS MATERIALIZED (
    -- A Member DUID sort lists Members the Family added on the form (no
    -- DUID yet) last in either direction (#960).
    SELECT *,row_number() OVER (ORDER BY
        CASE WHEN (filters->>'sort')='name' THEN lower(member_name) END,
        CASE WHEN (filters->>'sort')='name_desc' THEN lower(member_name) END DESC,
        CASE WHEN (filters->>'sort')='newest' THEN submitted_at END DESC,
        CASE WHEN (filters->>'sort')='oldest' THEN submitted_at END,
        CASE WHEN (filters->>'sort')='duid' AND entity_kind='member'
            THEN entity_key::bigint END NULLS LAST,
        CASE WHEN (filters->>'sort')='duid_desc' AND entity_kind='member'
            THEN entity_key::bigint END DESC NULLS LAST,id) AS ordinal
    FROM filtered ORDER BY ordinal
    LIMIT page_limit OFFSET page_offset
), detail AS (
    SELECT r.ordinal,r.id,r.ministry_duid,r.member_name,r.entity_kind,
        CASE WHEN r.entity_kind='member' THEN r.entity_key::bigint END AS member_duid,
        CASE WHEN r.entity_kind='proposed_member' THEN r.entity_key END AS proposed_id,
        r.action,r.state,r.outcome,r.submitted_at,
        r.revision=1 AS latest,
        -- Resolved in this statement so an export captures who held the work
        -- as of its data, not whoever holds that identity when it renders.
        (SELECT u.email FROM stewardship_portal_user u
            WHERE u.id=r.assignee_id) AS assignee,
        CASE WHEN r.action='leave' THEN (
            SELECT string_agg(DISTINCT p.canonical::jsonb->>'ministryRoleName',', '
                ORDER BY p.canonical::jsonb->>'ministryRoleName')
            FROM stewardship_snapshot_roster m
            JOIN stewardship_source_roster p ON p.id=m.payload_id
            WHERE m.snapshot_id=x.source_id AND r.person IS NOT NULL
                AND p.canonical::jsonb->>'member_key'=r.entity_key
                AND p.canonical::jsonb->>'ministry_key'=r.ministry_duid::text
                AND p.canonical::jsonb->'current'='true'::jsonb
        ) END AS current_role,
        CASE WHEN r.action='join' THEN coalesce(
            r.person->>'sex',r.proposed->>'gender') END AS gender,
        CASE WHEN r.action='join' AND
            pg_input_is_valid(coalesce(r.person->>'birthdate',r.proposed->>'birth_date'),'date')
            THEN CASE WHEN coalesce(r.person->>'birthdate',
                r.proposed->>'birth_date')::date<=x.report_date
                THEN extract(year FROM age(x.report_date,
                    coalesce(r.person->>'birthdate',r.proposed->>'birth_date')::date))::integer
                END END AS age,
        -- Leaders see published values, and the requesting Member's own on
        -- a standing request (#1591); Admins and Staff see operational ones.
        CASE WHEN r.action='join' THEN
            CASE WHEN NOT operational AND NOT r.consented AND coalesce(
                c.value->'publish_email','false'::jsonb)<>'true'::jsonb
                THEN 'not_published' ELSE 'available' END END AS email_visibility,
        CASE WHEN r.action='join' AND (operational OR r.consented
            OR c.value->'publish_email'='true'::jsonb)
            THEN CASE WHEN r.entity_kind='member' THEN c.value->'emails'
                ELSE jsonb_build_array(jsonb_build_object(
                    'value',r.proposed->>'email')) END END AS emails,
        CASE WHEN r.action='join' THEN
            CASE WHEN NOT operational AND NOT r.consented AND coalesce(
                c.value->'publish_phone','false'::jsonb)<>'true'::jsonb
                THEN 'not_published' ELSE 'available' END END AS phone_visibility,
        CASE WHEN r.action='join' AND (operational OR r.consented
            OR c.value->'publish_phone'='true'::jsonb)
            THEN CASE WHEN r.entity_kind='member' THEN c.value->'phones'
                ELSE jsonb_build_object('home',r.proposed->>'home_phone',
                    'mobile',r.proposed->>'mobile_phone',
                    'work',r.proposed->>'work_phone') END END AS phones,
        a.fields AS address
    FROM page r CROSS JOIN source x
    LEFT JOIN LATERAL (
        SELECT p.canonical::jsonb AS value FROM stewardship_snapshot_contact m
        JOIN stewardship_source_contact p ON p.id=m.payload_id
        WHERE r.action='join' AND r.person IS NOT NULL AND m.snapshot_id=x.source_id
            AND m.source_key='member:'||r.entity_key
    ) c ON true
    LEFT JOIN LATERAL (
        -- A Testing request shows a leader only an address ParishSoft
        -- publishes (#3151, above).
        SELECT CASE WHEN operational OR answers_mode='live'
            OR p.canonical::jsonb->'publishable'='true'::jsonb
            THEN p.canonical::jsonb->'fields' END AS fields
        FROM stewardship_snapshot_address m
        JOIN stewardship_source_address p ON p.id=m.payload_id
        WHERE r.action='join' AND (r.person IS NOT NULL OR r.proposed IS NOT NULL)
            AND m.snapshot_id=x.source_id
            AND m.source_key='family:'||r.family_duid::text||':primary'
    ) a ON true
), summary_page AS (
    SELECT * FROM summary_filtered ORDER BY
        CASE WHEN (filters->>'sort')='duid' THEN duid END,
        CASE WHEN (filters->>'sort')='duid_desc' THEN duid END DESC,
        CASE WHEN (filters->>'sort')='name_desc' THEN lower(name) END DESC,lower(name),duid
    LIMIT page_limit OFFSET CASE WHEN ministry_id::integer IS NULL
        THEN page_offset ELSE 0 END
)
SELECT CASE WHEN NOT z.values->'modules' OPERATOR(pg_catalog.?) 'ministry'
    THEN jsonb_build_object('disabled',true)
    WHEN x.id IS NULL THEN jsonb_build_object('unavailable',true)
    ELSE jsonb_build_object(
    'authorized',EXISTS(SELECT 1 FROM ministries),
    'authorization_scope',jsonb_build_object('capability','ministry_report',
        'operational',operational,'ministries',coalesce((SELECT jsonb_agg(duid ORDER BY duid)
            FROM ministries),'[]'::jsonb)),
    'metadata',jsonb_build_object('id',x.id,'name',x.name,'timezone',x.timezone,
        'source_id',x.source_id,'source_generation',x.source_generation,
        'source_as_of',x.source_as_of,'observed_at',x.observed_at,
        'report_date',x.report_date),
    'total',CASE WHEN ministry_id::integer IS NULL
        THEN (SELECT count(*) FROM summary_filtered)
        ELSE (SELECT count(*) FROM filtered) END,
    'summaries',coalesce((SELECT jsonb_agg(to_jsonb(p) ORDER BY
        CASE WHEN (filters->>'sort')='duid' THEN duid END,
        CASE WHEN (filters->>'sort')='duid_desc' THEN duid END DESC,
        CASE WHEN (filters->>'sort')='name_desc' THEN lower(name) END DESC,lower(name),duid)
        FROM summary_page p),'[]'::jsonb),
    'rows',coalesce((SELECT jsonb_agg(to_jsonb(d)-'ordinal' ORDER BY ordinal)
        FROM detail d),'[]'::jsonb)) END
FROM selected z LEFT JOIN source x ON true;
$$;

-- Refuse to commit unless each function is installed as declared, the guards are
-- still the triggers they were, and the replaced functions kept their owners,
-- grants, rights and settings.
DO $check$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_ministry_request_set_aside_v1(uuid)')
          AND NOT p.prosecdef AND p.provolatile='s'
          AND strpos(p.prosrc,'person.decision=''ignored''')>0
          AND strpos(p.prosrc,'tick.request_id=r.id')>0) THEN
        RAISE EXCEPTION 'Migration 0251: the reading of a request set aside is not installed as declared';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_ministry_revision_guard_v1()')
          AND strpos(p.prosrc,'OR public.stewardship_ministry_request_set_aside_v1(target.id)')>0) THEN
        RAISE EXCEPTION 'Migration 0251: the follow-up guard does not refuse a request set aside';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_ministry_roster_entry_guard_v1()')
          AND strpos(p.prosrc,'NEW.entered AND public.stewardship_ministry_request_set_aside_v1(target.id)')>0) THEN
        RAISE EXCEPTION 'Migration 0251: the roster entry guard does not refuse a request set aside';
    END IF;
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_ministry_followup_v1','stewardship_ministry_packet_v1','stewardship_ministry_report_v3',
            'stewardship_ministry_followup_v3','stewardship_ministry_packet_v2','stewardship_ministry_report_v5')
          AND strpos(p.prosrc,'stewardship_ministry_request_set_aside_v1(r.id) THEN 1+row_number() OVER versions')>0
          AND strpos(p.prosrc,CASE WHEN p.proname ~ 'followup' THEN '_set_aside_v1(r.id) AS set_aside'
              ELSE 'AND NOT (r.entity_kind=''proposed_member''' END)>0)<>6 THEN
        RAISE EXCEPTION 'Migration 0251: a Ministry list does not set aside an ignored New Member''s requests';
    END IF;
    IF (SELECT count(*) FROM pg_trigger t WHERE t.tgenabled='O' AND (
        t.tgrelid='public.stewardship_ministry_revision'::regclass
            AND t.tgfoid=to_regprocedure('public.stewardship_ministry_revision_guard_v1()')
        OR t.tgrelid='public.stewardship_ministry_roster_entry'::regclass
            AND t.tgfoid=to_regprocedure('public.stewardship_ministry_roster_entry_guard_v1()')))<>2 THEN
        RAISE EXCEPTION 'Migration 0251: a guard is not the trigger it was';
    END IF;
    IF current_setting('stewardship.migration_0251_acl', true) IS DISTINCT FROM (
        SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';' ORDER BY p.proname)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_ministry_revision_guard_v1',
            'stewardship_ministry_roster_entry_guard_v1',
            'stewardship_ministry_followup_v1',
            'stewardship_ministry_packet_v1',
            'stewardship_ministry_report_v3',
            'stewardship_ministry_followup_v3',
            'stewardship_ministry_packet_v2',
            'stewardship_ministry_report_v5')) THEN
        RAISE EXCEPTION 'Migration 0251: a replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
