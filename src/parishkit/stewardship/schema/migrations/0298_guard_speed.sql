-- Frozen forward migration file 0298 (the repository-wide file sequence,
-- assigned centrally): deciding many Ministry requests at once, and the Family
-- directory, read less (#4243; reports spec, "Campaign Family directory").
--
-- This file is installed by its Django migration in the reports app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- Each function is its last definition whole, with only this changed:
--   stewardship_ministry_revision_guard_v1 (0251's body)  the actor's authority
--     is read once per row, not twice, or three times for an Edit; and who leads
--     what, which reads the whole roster, only for an actor who is neither Staff
--     nor Administrator. stewardship_export_authorized_v1 is the rule of the
--     scope's 'operational', so each decision and each refusal stays the same.
--   stewardship_directory_report_v2 (0286's body)  a Family's heads are each
--     looked up by the snapshot's unique key, not joined to every Member by the
--     payload's: the two are always equal (stewardship_source_membership_guard).
--
-- Neither is SECURITY DEFINER, so there is nothing to repeat: CREATE OR REPLACE
-- keeps the owner and grants, and each statement names its fixed search_path, and
-- the directory STABLE and JIT off, again. The closing DO block compares all of them
-- with what was recorded first. No table, row, trigger, index or grant changes.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The functions' grants, settings, owner and other attributes before the
-- change. A transaction-local setting holds them, not a temporary table: the
-- migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0298_acl', (
    SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_ministry_revision_guard_v1',
            'stewardship_directory_report_v2')), true);

CREATE OR REPLACE FUNCTION public.stewardship_ministry_revision_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE target stewardship_ministry_request%ROWTYPE; campaign uuid; asked jsonb;
    reopen boolean; ticked boolean; undo boolean; confirmed boolean; operational boolean;
    led jsonb;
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
    -- The actor's authority, read once for every check of this row (#4243):
    -- after the lock, which activating a configuration (a change of roles) and
    -- promoting ParishSoft data take too, and again for the next row, so a role
    -- just taken away counts.
    -- Staff and Administrators hold every Ministry; only of anyone else is it
    -- asked which ones they lead, which reads the whole roster.
    operational := stewardship_export_authorized_v1(NEW.actor_id);
    IF NOT operational THEN
        led := stewardship_ministry_scope_v1(NEW.actor_id)->'ministries';
    END IF;
    -- Authority follows the request's current Ministry: the one an Edit
    -- carried forward, once edited (#1684).
    IF target.id IS NULL OR campaign IS NULL
       OR (target.state NOT IN ('new','assigned','in_progress') AND NOT reopen)
       -- Set aside with its ignored New Member: nobody decides it until the
       -- Ignore is undone (#3307).
       OR public.stewardship_ministry_request_set_aside_v1(target.id)
       OR NOT (operational OR coalesce(led OPERATOR(pg_catalog.@>)
           to_jsonb(coalesce(target.reviewed_ministry_duid,target.ministry_duid)),false))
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
           OR NOT (operational OR coalesce(led OPERATOR(pg_catalog.@>)
               to_jsonb(NEW.reviewed_ministry_duid),false))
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

CREATE OR REPLACE FUNCTION public.stewardship_directory_report_v2(
    campaign_uuid uuid, parameters jsonb, page_number integer DEFAULT NULL
) RETURNS jsonb LANGUAGE plpgsql STABLE
-- JIT compilation cost about 2.3 s per call at 2,500 Families and saved
-- nothing: the selection itself runs in well under a second.
SET jit TO off
SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE f jsonb:=parameters->'filters'; answer jsonb;
    report_mode text:=parameters->>'mode'; epoch_uuid uuid;
    counted timestamptz:=statement_timestamp(); funnel_needed boolean;
BEGIN
    IF jsonb_typeof(parameters) IS DISTINCT FROM 'object'
       OR NOT parameters OPERATOR(pg_catalog.?&) ARRAY['filters','postal','exact','family_id']
       OR parameters-ARRAY['filters','postal','exact','family_id','responses','mode','epoch']<>'{}'::jsonb
       OR jsonb_typeof(parameters->'postal') IS DISTINCT FROM 'boolean'
       OR jsonb_typeof(parameters->'exact') IS DISTINCT FROM 'boolean'
       OR jsonb_typeof(coalesce(parameters->'responses','false'::jsonb)) IS DISTINCT FROM 'boolean'
       OR jsonb_typeof(coalesce(parameters->'mode','"production"'::jsonb)) IS DISTINCT FROM 'string'
       OR coalesce(report_mode,'production') NOT IN ('production','testing')
       OR jsonb_typeof(coalesce(parameters->'epoch','null'::jsonb)) NOT IN ('null','string')
       OR (parameters->>'epoch' IS NOT NULL AND
           parameters->>'epoch' !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
       OR (coalesce(report_mode,'production')='testing')<>(parameters->>'epoch' IS NOT NULL)
       OR jsonb_typeof(parameters->'family_id') NOT IN ('null','string')
       OR (parameters->>'family_id' IS NOT NULL AND
           parameters->>'family_id' !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
       OR (parameters->'exact'='false'::jsonb AND parameters->>'family_id' IS NOT NULL)
       OR jsonb_typeof(f) IS DISTINCT FROM 'object'
       OR NOT f OPERATOR(pg_catalog.?&) ARRAY['search','reason','phone','response','sort']
       -- reach and check are optional (= any).
       OR f-ARRAY['search','reason','phone','response','sort','reach','check']<>'{}'::jsonb
       OR EXISTS(SELECT 1 FROM jsonb_each(f) WHERE jsonb_typeof(value)<>'string')
       OR length(f->>'search')>200
       OR f->>'reason' NOT IN ('any','no_head','no_address','invalid_address','provider_refused','deliverable')
       OR f->>'phone' NOT IN ('any','yes','no')
       OR f->>'response' NOT IN ('any','yes','no','submitted','more-than-once','started',
           'progressed','opened-only','never-opened','link-followed','link-not-followed',
           'not-invited','not-submitted')
       OR f->>'sort' NOT IN ('likely','name','name_desc','duid','duid_desc','invited','invited_desc','link','link_desc',
           'opened','opened_desc','progressed','progressed_desc','submitted','submitted_desc',
           'last','last_desc','submissions','submissions_desc','envelope','envelope_desc',
           'deliverable','deliverable_desc','responded','responded_desc')
       OR coalesce(f->>'reach','any') NOT IN ('any','email','mail','neither')
       OR coalesce(f->>'check','any') NOT IN ('any','anything','mailing-name','envelope')
       OR (page_number IS NOT NULL AND page_number NOT BETWEEN 1 AND 10000)
    THEN RAISE EXCEPTION 'Invalid directory report parameters' USING ERRCODE='23514'; END IF;
    report_mode:=coalesce(report_mode,'production');
    epoch_uuid:=(parameters->>'epoch')::uuid;
    -- The funnel is read only when a filter, a column or the order uses it.
    -- The envelope number, deliverable and responded orders read the
    -- selection's own columns, not the funnel.
    funnel_needed:=f->>'response'<>'any' OR f->>'sort' NOT IN ('likely','name','name_desc','duid','duid_desc',
            'envelope','envelope_desc','deliverable','deliverable_desc','responded','responded_desc')
        OR coalesce((parameters->>'responses')::boolean,false);
    -- BEGIN DIRECTORY SELECTION
WITH selected AS MATERIALIZED (
    SELECT c.id,cc.name,
        CASE WHEN c.state='archived' THEN k.source_snapshot_id
             ELSE sc.snapshot_id END AS source_id
    FROM stewardship_campaign c
    JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id
    LEFT JOIN stewardship_campaign_credentials k ON k.campaign_id=c.id
    LEFT JOIN stewardship_source_current sc ON sc.singleton
    WHERE c.id=campaign_uuid
), source AS MATERIALIZED (
    SELECT x.id,x.name,s.id AS source_id,s.generation AS source_generation,
        s.promoted_at AS source_as_of,s.organization_id
    FROM selected x JOIN stewardship_source_snapshot s ON s.id=x.source_id
    WHERE s.state='promoted' AND s.compacted_at IS NULL
), options AS (
    SELECT f AS f
), name_trim AS (
    -- Every character Python's str.strip() removes (str.isspace), so names
    -- trimmed here match family_names.py exactly: search and sort use the
    -- same string the page shows, even with tabs or no-break spaces.
    SELECT E' \t\n\x0b\x0c\r\x1c\x1d\x1e\x1f\u0085                 　'::text AS ws
), funnel AS MATERIALIZED (
    -- The Response dashboard's own per-Family rows at the instant counted.
    -- A false funnel_needed is a one-time filter: the function never runs.
    SELECT r.* FROM stewardship_family_response_v1(campaign_uuid,report_mode,epoch_uuid,counted) r
    WHERE funnel_needed
), family_source AS MATERIALIZED (
    SELECT m.source_key,p.canonical::jsonb AS value
    FROM source s JOIN stewardship_snapshot_family m ON m.snapshot_id=s.source_id
    JOIN stewardship_source_family p ON p.id=m.payload_id
    WHERE p.canonical::jsonb->'portal_eligible'='true'::jsonb
), inactive_source AS MATERIALIZED (
    -- Under a Response filter that follows a dashboard tile, the campaign's
    -- Families the current data no longer lists as active and registered,
    -- so each list keeps its dashboard count. The current data's record
    -- when it still has one, else an empty object (no name, heads or
    -- envelope). The active-only choices (and v1's yes and no) skip it.
    SELECT u.family_duid::text AS source_key,coalesce(p.canonical::jsonb,'{}'::jsonb) AS value
    FROM funnel u CROSS JOIN source s CROSS JOIN options o
    LEFT JOIN stewardship_snapshot_family m
        ON m.snapshot_id=s.source_id AND m.source_key=u.family_duid::text
    LEFT JOIN stewardship_source_family p ON p.id=m.payload_id
    WHERE o.f->>'response' NOT IN ('any','yes','no','not-invited','not-submitted')
      AND NOT EXISTS(SELECT 1 FROM family_source x WHERE x.source_key=u.family_duid::text)
), listed_source AS MATERIALIZED (
    SELECT source_key,value,true AS active FROM family_source
    UNION ALL
    SELECT source_key,value,false FROM inactive_source
), members AS NOT MATERIALIZED (
    SELECT p.source_key,p.family_key,p.canonical::jsonb AS value
    FROM source s JOIN stewardship_snapshot_member m ON m.snapshot_id=s.source_id
    JOIN stewardship_source_member p ON p.id=m.payload_id
    WHERE p.canonical::jsonb->'active'='true'::jsonb
), contacts AS NOT MATERIALIZED (
    SELECT m.source_key,p.canonical::jsonb AS value
    FROM source s JOIN stewardship_snapshot_contact m ON m.snapshot_id=s.source_id
    JOIN stewardship_source_contact p ON p.id=m.payload_id
), addresses AS NOT MATERIALIZED (
    SELECT m.source_key,p.canonical::jsonb->'fields' AS fields
    FROM source s JOIN stewardship_snapshot_address m ON m.snapshot_id=s.source_id
    JOIN stewardship_source_address p ON p.id=m.payload_id
), head_emails AS MATERIALIZED (
    -- Every head's email entries in one set-based pass. Per-Family
    -- subqueries repeated the contacts lookup once for every Family.
    SELECT f.source_key,e.value AS email
    FROM family_source f
    CROSS JOIN LATERAL jsonb_array_elements_text(f.value->'active_head_duids') h(head)
    JOIN contacts c ON c.source_key='member:'||h.head
    CROSS JOIN LATERAL jsonb_array_elements(c.value->'emails') e
), email_counts AS MATERIALIZED (
    SELECT x.source_key,count(*) AS address_count,
        count(*) FILTER (WHERE x.email->'valid'='true'::jsonb) AS eligible,
        count(*) FILTER (WHERE x.email->'valid'='true'::jsonb AND NOT EXISTS (
            SELECT 1 FROM stewardship_recipient_refusal r
            WHERE r.organization_id=s.organization_id
              AND r.family_duid=x.source_key::bigint
              AND r.address=x.email->>'value' AND NOT EXISTS (
                  SELECT 1 FROM stewardship_recipient_resolution z
                  WHERE z.refusal_id=r.id)
        )) AS deliverable
    FROM head_emails x CROSS JOIN source s
    GROUP BY x.source_key
), base AS MATERIALIZED (
    -- An inactive Family has no email or postal reach: campaign mail is
    -- not sent to it. Its funnel instants are the dashboard's, with the
    -- implied ones (a submission implies the form was opened and its
    -- first step passed; progress implies the form was opened).
    SELECT f.source_key,f.source_key::bigint AS family_duid,i.id AS family_id,f.active,
        CASE WHEN f.value<>'{}'::jsonb THEN
        coalesce(nullif(btrim(f.value->>'lastName',(SELECT ws FROM name_trim)),''),
            nullif(btrim(f.value->>'mailingName',(SELECT ws FROM name_trim)),''),
            nullif(concat_ws(' ',nullif(btrim(f.value->>'firstName',(SELECT ws FROM name_trim)),''),
                nullif(btrim(f.value->>'lastName',(SELECT ws FROM name_trim)),'')),''),
            -- A blank name is a gap in the data (#1216).
            'Name not recorded in ParishSoft') END AS family_name,
        -- Whether family_name is the Family's own surname, not a stand-in
        -- for a blank lastName (family_names.family_last_name, #2320).
        nullif(btrim(f.value->>'lastName',(SELECT ws FROM name_trim)),'') IS NOT NULL
            AS surname_recorded,
        coalesce(f.value->'active_head_duids','[]'::jsonb) AS head_duids,
        concat_ws(' ',f.value->>'firstName',f.value->>'lastName') AS search_name,
        coalesce(f.value->>'envelopeNumber','') AS envelope_number,
        coalesce(jsonb_array_length(f.value->'active_head_duids'),0) AS head_count,
        coalesce(ec.address_count,0) AS address_count,
        f.active AND coalesce(ec.eligible,0)>0 AS email_eligible,
        f.active AND coalesce(ec.deliverable,0)>0 AS email_deliverable,
        EXISTS(SELECT 1 FROM stewardship_submission r WHERE r.family_id=i.id
            AND r.campaign_id=campaign_uuid AND r.mode='live') AS responded,
        -- A usable mailing address: a street line and a city, plus a state or
        -- a postal code. The postal mail-merge export includes only these.
        f.active AND EXISTS(SELECT 1 FROM addresses a
            WHERE a.source_key='family:'||f.source_key||':primary'
              AND nullif(btrim(a.fields->>'primaryAddress1'),'') IS NOT NULL
              AND nullif(btrim(a.fields->>'primaryCity'),'') IS NOT NULL
              AND (nullif(btrim(a.fields->>'primaryState'),'') IS NOT NULL
                   OR nullif(btrim(a.fields->>'primaryPostalCode'),'') IS NOT NULL))
            AS mailable,
        -- The two launch-day ParishSoft data problems, as the response
        -- lists judged them (source.snapshot_names): a mailing name that is
        -- missing or only whitespace, and an envelope number of exactly 0.
        f.active AND (jsonb_typeof(f.value->'mailingName') IS DISTINCT FROM 'string'
            OR btrim(f.value->>'mailingName',(SELECT ws FROM name_trim))='') AS mailing_name_blank,
        f.active AND jsonb_typeof(f.value->'envelopeNumber')='number'
            AND f.value->>'envelopeNumber'='0' AS envelope_zero,
        u.invited_at,u.link_at,
        least(u.form_at,u.progress_at,u.submitted_at) AS form_opened_at,
        least(u.progress_at,u.submitted_at) AS progressed_at,
        u.submitted_at,u.last_submitted_at,coalesce(u.submissions,0) AS submissions
    FROM listed_source f CROSS JOIN source s
    LEFT JOIN stewardship_family_campaign i
        ON i.campaign_id=s.id AND i.family_duid=f.source_key::bigint
    LEFT JOIN email_counts ec ON ec.source_key=f.source_key
    LEFT JOIN funnel u ON u.family_id=i.id
), head_names AS MATERIALIZED (
    -- Each head's first and last name for the Family as shown
    -- (family_names.family_heads_name), encoded as
    -- stewardship_family_head_part_v1 encodes them: a JSON array
    -- [first,last], '' for a nameless head. Each head is looked up by the
    -- snapshot's unique key, which its guard keeps equal to the payload's;
    -- OFFSET 0 keeps the lookup whole. Joined to members instead, planned
    -- for one Family, every head read every Member again (#4243).
    SELECT b.source_key,array_agg(p.part ORDER BY stewardship_household_order_v1(m.value,h.head::bigint))
        FILTER (WHERE p.part<>'') AS parts
    FROM base b
    CROSS JOIN LATERAL jsonb_array_elements_text(b.head_duids) h(head)
    CROSS JOIN LATERAL (SELECT y.canonical::jsonb AS value FROM source s
        JOIN stewardship_snapshot_member x ON x.snapshot_id=s.source_id AND x.source_key=h.head
        JOIN stewardship_source_member y ON y.id=x.payload_id
        WHERE y.canonical::jsonb->'active'='true'::jsonb OFFSET 0) m
    CROSS JOIN LATERAL (SELECT btrim(coalesce(m.value->>'firstName',''),(SELECT ws FROM name_trim)),
        btrim(coalesce(m.value->>'lastName',''),(SELECT ws FROM name_trim))) t(first,last)
    CROSS JOIN LATERAL (SELECT CASE WHEN t.first='' AND t.last='' THEN ''
        ELSE jsonb_build_array(t.first,t.last)::text END) p(part)
    GROUP BY b.source_key
), rows AS MATERIALIZED (
    SELECT b.*,CASE WHEN NOT active THEN 'inactive'
        WHEN email_deliverable THEN 'deliverable'
        WHEN head_count=0 THEN 'no_head' WHEN address_count=0 THEN 'no_address'
        WHEN NOT email_eligible THEN 'invalid_address'
        ELSE 'provider_refused' END AS reason,
        -- The Family as shown (family_names.family_heads_name): "Squyres,
        -- Tracy and Jeff", or "Kelly / Thieneman, Maureen / Linda" when the
        -- heads have other surnames, or when a blank lastName leaves the
        -- Family no surname of its own (#2320). Search matches it and
        -- same-surname Families sort by it; the page computes it again for
        -- display, from the rows' surname_recorded.
        stewardship_family_heads_name_v2(family_name,surname_recorded,n.parts) AS display_name
    FROM base b LEFT JOIN head_names n ON n.source_key=b.source_key
), searched AS MATERIALIZED (
    -- The search as read (#4045); no row, and so no work below, when it is blank.
    SELECT t.value,t.value->>'text' AS typed,t.value->>'phone' AS phone,t.value->>'email' AS email,
        jsonb_array_length(t.value->'words')=1 AS single
    FROM options o CROSS JOIN LATERAL (SELECT stewardship_family_search_v1(o.f->>'search')) t(value)
    WHERE btrim(o.f->>'search',(SELECT ws FROM name_trim))<>''
), search_words AS MATERIALIZED (
    SELECT w.* FROM searched s CROSS JOIN LATERAL jsonb_to_recordset(s.value->'words')
        AS w(part text,word text,before text,after text,forms text[])
), search_people AS MATERIALIZED (
    -- Every active Member by first, last and nickname (#664), in one pass over
    -- the snapshot's Members. The matched Member is never returned.
    SELECT m.family_key,string_agg(concat_ws(' ',m.value->>'firstName',m.value->>'lastName',
        m.value->>'nickName',m.value->>'lastName'),' ') AS names
    FROM members m WHERE EXISTS(SELECT 1 FROM searched) GROUP BY m.family_key
), search_text AS MATERIALIZED (
    -- Each Family's names and address as one text, a space before each word.
    SELECT r.source_key,r.family_duid::text AS duid,r.envelope_number AS envelope,
        ' '||coalesce(a.place,'')||' ' AS place,
        ' '||stewardship_search_fold_v1(concat_ws(' ',r.display_name,r.search_name,p.names))
            ||' '||coalesce(a.place,'') AS words
    FROM rows r LEFT JOIN search_people p ON p.family_key=r.source_key
    LEFT JOIN LATERAL (SELECT stewardship_search_fold_v1(string_agg(v.value,' ')) AS place
        FROM addresses a CROSS JOIN LATERAL jsonb_each_text(a.fields) v
        WHERE a.source_key='family:'||r.source_key||':primary') a ON true
    WHERE EXISTS(SELECT 1 FROM searched)
), search_phones AS MATERIALIZED (
    -- The numbers Contact details shows: the Family's and its active Members',
    -- without extension or country code. A number stored without its area code
    -- matches the end of the one typed.
    SELECT DISTINCT c.family_key FROM (
        SELECT substr(c.source_key,8) AS family_key,c.value FROM contacts c
        WHERE starts_with(c.source_key,'family:')
        UNION ALL
        SELECT m.family_key,c.value FROM members m JOIN contacts c ON c.source_key='member:'||m.source_key
    ) c CROSS JOIN LATERAL jsonb_each_text(c.value->'phones') p
    CROSS JOIN LATERAL (SELECT regexp_replace(regexp_replace(regexp_replace(p.value,
        '([0-9])\s*[;,#xe].*$','\1','i'),'[^0-9]','','g'),'^1([0-9]{10})$','\1')) n(digits)
    JOIN searched s ON right(n.digits,length(s.phone))=s.phone
        OR (length(n.digits)=7 AND right(s.phone,7)=n.digits)
    WHERE (SELECT phone FROM searched) IS NOT NULL
), search_emails AS MATERIALIZED (
    -- The addresses Contact details shows: the active heads'.
    SELECT DISTINCT x.source_key FROM head_emails x
    JOIN searched s ON position(s.email IN lower(x.email->>'value'))>0
), search_matches AS MATERIALIZED (
    -- Every typed word is somewhere in the names or the address, anywhere in a
    -- word (a single letter: at its start), or is
    --   part of the DUID or envelope number, or beside other words all of it;
    --   a telephone number's or an email address's;
    --   another way to write a street word, beside a word of the address, so
    --   that "Mary Lane" does not list each Mary on some "Ln".
    -- What was typed as one run is enough by itself: the earlier rule, kept so
    -- that no search finds less than it did.
    SELECT t.source_key FROM search_text t CROSS JOIN searched s
    WHERE s.typed<>'' AND (position(s.typed IN t.words)>0 OR NOT EXISTS(
        SELECT 1 FROM search_words w WHERE NOT (
            position(CASE WHEN length(w.word)=1 THEN ' ' ELSE '' END||w.word IN t.words)>0
            OR CASE WHEN s.single THEN position(w.word IN t.duid)>0 OR position(w.word IN t.envelope)>0
                ELSE w.word IN (t.duid,t.envelope) END
            OR (w.part='phone' AND t.source_key IN (SELECT family_key FROM search_phones))
            OR (w.part='email' AND t.source_key IN (SELECT source_key FROM search_emails))
            OR ((coalesce(position(w.before IN t.place),0)>0 OR coalesce(position(w.after IN t.place),0)>0)
                AND EXISTS(SELECT 1 FROM unnest(w.forms) form WHERE position(' '||form||' ' IN t.place)>0)))))
), filtered AS MATERIALIZED (
    -- 'postal' selects the mail-merge columns only; it does not narrow the
    -- rows, so mailing details cover exactly the filtered Families (#202).
    SELECT r.* FROM rows r CROSS JOIN options o
    WHERE (NOT (parameters->>'exact')::boolean OR family_id=(parameters->>'family_id')::uuid)
      AND (o.f->>'reason'='any' OR reason=o.f->>'reason')
      AND (o.f->>'phone'='any' OR (
          EXISTS(SELECT 1 FROM contacts c WHERE c.source_key='family:'||r.source_key
              AND c.value->'phones'<>'{}'::jsonb)
          OR EXISTS(SELECT 1 FROM members m JOIN contacts c
              ON c.source_key='member:'||m.source_key WHERE m.family_key=r.source_key
              AND c.value->'phones'<>'{}'::jsonb)
          )=(o.f->>'phone'='yes'))
      -- The Response choices, as the response lists chose their rows.
      AND CASE o.f->>'response'
          WHEN 'submitted' THEN submitted_at IS NOT NULL
          WHEN 'more-than-once' THEN submissions>1
          WHEN 'started' THEN form_opened_at IS NOT NULL AND submitted_at IS NULL
          WHEN 'progressed' THEN progressed_at IS NOT NULL AND submitted_at IS NULL
          WHEN 'opened-only' THEN form_opened_at IS NOT NULL AND progressed_at IS NULL
          WHEN 'never-opened' THEN invited_at IS NOT NULL AND form_opened_at IS NULL
          WHEN 'link-followed' THEN invited_at IS NOT NULL AND form_opened_at IS NULL
              AND link_at IS NOT NULL
          WHEN 'link-not-followed' THEN invited_at IS NOT NULL AND form_opened_at IS NULL
              AND link_at IS NULL
          -- A submission implies the form was opened (form_opened_at).
          -- A response status, not a postal list (#951): only Families with a
          -- campaign record, since no invitation can go to one without.
          WHEN 'not-invited' THEN active AND family_id IS NOT NULL
              AND invited_at IS NULL AND form_opened_at IS NULL
          WHEN 'not-submitted' THEN active AND submitted_at IS NULL
          -- v1's choices, as the selection before v2 read them.
          WHEN 'yes' THEN active AND submitted_at IS NOT NULL
          WHEN 'no' THEN active AND submitted_at IS NULL
          ELSE true END
      AND CASE coalesce(o.f->>'check','any')
          WHEN 'anything' THEN mailing_name_blank OR envelope_zero
          WHEN 'mailing-name' THEN mailing_name_blank
          WHEN 'envelope' THEN envelope_zero
          ELSE true END
      AND CASE coalesce(o.f->>'reach','any')
          WHEN 'email' THEN email_deliverable
          WHEN 'mail' THEN NOT email_deliverable AND mailable
          WHEN 'neither' THEN NOT email_deliverable AND NOT mailable
          ELSE true END
      AND (NOT EXISTS(SELECT 1 FROM searched)
          OR r.source_key IN (SELECT source_key FROM search_matches))
), ordered AS (
    -- Surname first, then the whole shown name, then the DUID. The DUID and
    -- each response column sort either way, a response column with missing
    -- values last, then by name. The envelope number sorts as a number with
    -- a blank one last either way; Campaign email deliverable by its state
    -- (No, by the Email availability filter's reasons in order, then No
    -- longer in this campaign, then Yes); Responded No before Yes. Each
    -- descending order is its ascending one reversed, and rows equal in it
    -- keep the default name order (#2996).
    -- 'likely' is Find a Family's (#4045): first the Families whose shown name
    -- has the most of the typed words, each at the start of a word, so that "Ann
    -- Hill" is not below every Joanne on some Hill Road.
    SELECT r.*,row_number() OVER (ORDER BY
        CASE WHEN o.f->>'sort'='likely' THEN (SELECT count(*)
            FROM (SELECT ' '||stewardship_search_fold_v1(r.display_name) AS name OFFSET 0) shown
            JOIN search_words w ON position(' '||w.word IN shown.name)>0) END DESC,
        CASE WHEN o.f->>'sort'='name' THEN lower(family_name) END,
        CASE WHEN o.f->>'sort'='name' THEN lower(display_name) END,
        CASE WHEN o.f->>'sort'='name_desc' THEN lower(family_name) END DESC NULLS LAST,
        CASE WHEN o.f->>'sort'='name_desc' THEN lower(display_name) END DESC NULLS LAST,
        CASE WHEN o.f->>'sort'='duid_desc' THEN family_duid END DESC,
        CASE o.f->>'sort' WHEN 'invited' THEN invited_at WHEN 'link' THEN link_at
            WHEN 'opened' THEN form_opened_at WHEN 'progressed' THEN progressed_at
            WHEN 'submitted' THEN submitted_at WHEN 'last' THEN last_submitted_at END,
        CASE o.f->>'sort' WHEN 'invited_desc' THEN invited_at WHEN 'link_desc' THEN link_at
            WHEN 'opened_desc' THEN form_opened_at WHEN 'progressed_desc' THEN progressed_at
            WHEN 'submitted_desc' THEN submitted_at WHEN 'last_desc' THEN last_submitted_at
            END DESC NULLS LAST,
        CASE WHEN o.f->>'sort'='submissions' THEN submissions END,
        CASE WHEN o.f->>'sort'='submissions_desc' THEN submissions END DESC NULLS LAST,
        CASE WHEN o.f->>'sort'='envelope' AND envelope_number ~ '^-?[0-9]+$'
            THEN envelope_number::numeric END NULLS LAST,
        CASE WHEN o.f->>'sort'='envelope_desc' AND envelope_number ~ '^-?[0-9]+$'
            THEN envelope_number::numeric END DESC NULLS LAST,
        CASE WHEN o.f->>'sort'='deliverable' THEN array_position(ARRAY['no_head','no_address',
            'invalid_address','provider_refused','inactive','deliverable'],reason) END,
        CASE WHEN o.f->>'sort'='deliverable_desc' THEN array_position(ARRAY['no_head','no_address',
            'invalid_address','provider_refused','inactive','deliverable'],reason) END DESC,
        CASE WHEN o.f->>'sort'='responded' THEN responded END,
        CASE WHEN o.f->>'sort'='responded_desc' THEN responded END DESC,
        CASE WHEN o.f->>'sort' NOT IN ('name','name_desc','duid','duid_desc') THEN lower(family_name) END,
        CASE WHEN o.f->>'sort' NOT IN ('name','name_desc','duid','duid_desc') THEN lower(display_name) END,
        family_duid) AS ordinal
    FROM filtered r CROSS JOIN options o
), page AS MATERIALIZED (
    SELECT * FROM ordered ORDER BY ordinal LIMIT CASE WHEN page_number IS NULL THEN NULL ELSE 50 END OFFSET CASE WHEN page_number IS NULL THEN 0 ELSE (page_number-1)*50 END
), page_heads AS MATERIALIZED (
    -- The shown page's heads, each looked up as in head_names.
    SELECT p.source_key,jsonb_agg(jsonb_build_object('duid',h.head,
            'name',concat_ws(' ',nullif(n.first,''),nullif(n.last,'')),
            'first',n.first,'last',n.last)
            ORDER BY stewardship_household_order_v1(m.value,h.head::bigint)) AS heads
    FROM page p
    CROSS JOIN LATERAL jsonb_array_elements_text(p.head_duids) h(head)
    CROSS JOIN LATERAL (SELECT y.canonical::jsonb AS value FROM source s
        JOIN stewardship_snapshot_member x ON x.snapshot_id=s.source_id AND x.source_key=h.head
        JOIN stewardship_source_member y ON y.id=x.payload_id
        WHERE y.canonical::jsonb->'active'='true'::jsonb OFFSET 0) m
    CROSS JOIN LATERAL (SELECT btrim(coalesce(m.value->>'firstName',''),(SELECT ws FROM name_trim)),
        btrim(coalesce(m.value->>'lastName',''),(SELECT ws FROM name_trim))) n(first,last)
    GROUP BY p.source_key
), details AS (
    -- Only the selected page constructs display-only private contact JSON.
    SELECT p.*,f.value->>'envelopeNumber' AS envelope,
        coalesce(ph.heads,'[]'::jsonb) AS heads,
        coalesce((SELECT jsonb_agg(jsonb_build_object('owner',v.owner,'kind',phone.key,
            'value',phone.value) ORDER BY v.owner,phone.key,phone.value)
            FROM (
                SELECT 'Family' AS owner,c.value FROM contacts c
                WHERE c.source_key='family:'||p.source_key
                UNION ALL
                SELECT btrim(concat_ws(' ',m.value->>'firstName',m.value->>'lastName')),
                    c.value FROM members m
                    JOIN contacts c ON c.source_key='member:'||m.source_key
                WHERE m.family_key=p.source_key
            ) v CROSS JOIN LATERAL jsonb_each_text(v.value->'phones') phone),
            '[]'::jsonb) AS phones,
        coalesce((SELECT a.fields FROM addresses a
            WHERE a.source_key='family:'||p.source_key||':primary'),
            '{}'::jsonb) AS address
    FROM page p JOIN listed_source f ON f.source_key=p.source_key
    LEFT JOIN page_heads ph ON ph.source_key=p.source_key
)
SELECT jsonb_build_object('metadata',to_jsonb(s)||jsonb_build_object('report_mode',report_mode,
        'counted_at',CASE WHEN funnel_needed THEN counted END),
    'total',(SELECT count(*) FROM filtered),
    'active_total',(SELECT count(*) FROM rows WHERE active),
    'postal_total',(SELECT count(*) FROM rows WHERE active AND NOT email_deliverable),
    'unreachable_total',(SELECT count(*) FROM rows
        WHERE active AND NOT email_deliverable AND NOT mailable),
    'rows',coalesce((SELECT jsonb_agg(
        to_jsonb(p)-ARRAY['ordinal','head_count','address_count','search_name','envelope_number','source_key','display_name','head_duids']
        ORDER BY ordinal) FROM details p),'[]'::jsonb)) INTO answer FROM source s;
    -- END DIRECTORY SELECTION
    RETURN answer;
END $$;

DO $check$
BEGIN
    -- One definition of each, whose body is exactly the one above (the md5).
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        JOIN (VALUES
            ('stewardship_ministry_revision_guard_v1','fa0223aa4c2720faf5879275f96c9f75','v',
                '{"search_path=pg_catalog, public, pg_temp"}'),
            ('stewardship_directory_report_v2','b4a7758c2739cc17a6ff93ebc93ff24d','s',
                '{jit=off,"search_path=pg_catalog, public, pg_temp"}')
        ) AS wanted(name, body, volatility, settings) ON wanted.name=p.proname
        WHERE n.nspname='public' AND NOT p.prosecdef
          AND p.provolatile::text=wanted.volatility
          AND p.proconfig::text=wanted.settings
          AND md5(p.prosrc)=wanted.body)<>2 THEN
        RAISE EXCEPTION 'Migration 0298: a function is not installed as written';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t
        WHERE t.tgrelid='public.stewardship_ministry_revision'::regclass
          AND t.tgfoid=to_regprocedure('public.stewardship_ministry_revision_guard_v1()')
          AND NOT t.tgisinternal AND t.tgenabled='O') THEN
        RAISE EXCEPTION 'Migration 0298: the follow-up guard is not the trigger it was';
    END IF;
    IF current_setting('stewardship.migration_0298_acl', true) IS DISTINCT FROM (
        SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_ministry_revision_guard_v1',
            'stewardship_directory_report_v2')) THEN
        RAISE EXCEPTION 'Migration 0298: a replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
