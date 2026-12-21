-- Frozen forward migration file 0257 (the repository-wide file sequence,
-- assigned by the coordinator): a Ministry's leaders do not see a Member's
-- unpublished contact details because of a No that nobody gave (#3490; reports
-- spec, "Ministry change summary"). This file is installed by its Django migration
-- in the reports app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and checks the
-- copy of stewardship_ministry_packet_v1 against the baseline. Reversing needs its
-- own forward migration.
--
-- A Member whose current answer is "Cannot participate in any ministries" shares
-- no unpublished contact detail with leaders (#1591). That answer is the one in the
-- Family's latest response that answers it for the Member. A Submit from a page
-- that is out of date can store a No for a Member whose Ministries the page did not
-- ask about, because it did not show the Member or showed them as moved or deceased,
-- and the response then names the Member under "not_asked" in its card_answers.
-- Nobody gave that No, so the 'answered' part of each function now passes over it,
-- and the earlier Yes stays the current answer. A response without card_answers, or
-- without that key, names nobody, so nothing stored before it reads differently.
--
-- Each function is its newest earlier definition whole (stewardship_ministry_packet_v1
-- and _v2 from 0251, stewardship_ministry_report_v3 and _v5 from 0253) with one
-- condition and its comment added. _v2 and _v5 read a Testing rehearsal, which never
-- shares unpublished details, and change alike so that the copies stay the same.
--
-- None is SECURITY DEFINER and no file gives one a REVOKE, GRANT or ALTER, so there
-- is nothing to repeat: CREATE OR REPLACE keeps the owner and grants, and each
-- statement names STABLE, its fixed search_path and (the reports) JIT off again. The
-- closing DO block compares all of them with what was recorded first. No table, row
-- or grant changes.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The functions' grants, settings, owner and other attributes before the
-- replacement, compared in the DO block. A transaction-local setting holds them:
-- the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0257_acl', (
    SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_ministry_packet_v1',
            'stewardship_ministry_packet_v2',
            'stewardship_ministry_report_v3',
            'stewardship_ministry_report_v5')), true);

-- stewardship_ministry_packet_v1: copied whole from its newest definition (0251).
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
    -- Nor can the No stored for a person the submitted page did not ask about,
    -- whom the response names under 'not_asked' (#3490): nobody gave it.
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
        AND (s.card_answers->'not_asked' OPERATOR(pg_catalog.?) e.key) IS NOT TRUE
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

-- stewardship_ministry_report_v3: copied whole from its newest definition (0253).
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
    -- Nor can the No stored for a person the submitted page did not ask about,
    -- whom the response names under 'not_asked' (#3490): nobody gave it.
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
        AND (s.card_answers->'not_asked' OPERATOR(pg_catalog.?) e.key) IS NOT TRUE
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
                AND public.stewardship_ministry_role_counts_v1(p.canonical::jsonb, x.values)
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

-- stewardship_ministry_packet_v2: copied whole from its newest definition (0251).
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
    -- Nor can the No stored for a person the submitted page did not ask about,
    -- whom the response names under 'not_asked' (#3490): nobody gave it.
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
        AND (s.card_answers->'not_asked' OPERATOR(pg_catalog.?) e.key) IS NOT TRUE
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

-- stewardship_ministry_report_v5: copied whole from its newest definition (0253).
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
    -- Nor can the No stored for a person the submitted page did not ask about,
    -- whom the response names under 'not_asked' (#3490): nobody gave it.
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
        AND (s.card_answers->'not_asked' OPERATOR(pg_catalog.?) e.key) IS NOT TRUE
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
                AND public.stewardship_ministry_role_counts_v1(p.canonical::jsonb, x.values)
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

DO $check$
BEGIN
    -- One definition of each, whose body is exactly the one above (the md5).
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        JOIN (VALUES
            ('stewardship_ministry_packet_v1','1941c904097006896c3b9bf3954261d2'),
            ('stewardship_ministry_packet_v2','9a152c94a1869da0a957582a31d78cae'),
            ('stewardship_ministry_report_v3','27f160278363bd92ef5bb68725701413'),
            ('stewardship_ministry_report_v5','466f01de5cc970d4880dec4e88d3e4ed')
        ) AS wanted(name, body) ON wanted.name=p.proname
        WHERE n.nspname='public' AND NOT p.prosecdef AND p.provolatile='s'
          AND p.proconfig[1]='search_path=pg_catalog, public, pg_temp'
          AND md5(p.prosrc)=wanted.body)<>4 THEN
        RAISE EXCEPTION 'Migration 0257: a Ministry list still takes a No that nobody gave';
    END IF;
    IF current_setting('stewardship.migration_0257_acl', true) IS DISTINCT FROM (
        SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_ministry_packet_v1',
            'stewardship_ministry_packet_v2',
            'stewardship_ministry_report_v3',
            'stewardship_ministry_report_v5')) THEN
        RAISE EXCEPTION 'Migration 0257: a replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
