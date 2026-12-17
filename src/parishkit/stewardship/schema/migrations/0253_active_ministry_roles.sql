-- Frozen forward migration file 0253 (the repository-wide file sequence,
-- assigned by the coordinator): a campaign chooses which ParishSoft Ministry
-- roles count as active (#3369; data spec, "Active Ministry roles"). This file is
-- installed by its Django migration in the responses app and must never change
-- once released; tests/stewardship/test_schema_migration_files.py pins its digest
-- and checks the copies here against the baseline. Reversing needs its own
-- forward migration.
--
-- A roster row's stored "current" says only that its dates make it current. A
-- campaign's optional ministry_inactive_roles lists the role names that don't
-- count there, and null for a membership with no role. Absent or empty, every
-- role counts, as before, so no campaign changes by this file, and the release
-- before it, which never writes the key, reads and writes as it did.
--
-- New, each a plain read that runs as its caller:
--
-- * stewardship_ministry_role_key_v1: the form a role is compared in, NULL for no
--   role (null, missing, not a text, empty or only whitespace). Names compare as
--   the leader roles do (0042).
-- * stewardship_ministry_role_counts_v1: the one rule, whether a roster row's role
--   counts under a campaign's values. Python's twin is role_counts
--   (campaigns/active_roles.py).
--
-- Each copied function is its newest earlier definition whole, with only this
-- change:
--
-- * stewardship_response_ministry_current_v1 and
--   stewardship_response_ministry_held_v1 read the row's role too, by the active
--   configuration of the Family's campaign. Through them so do the guards of a
--   Family's answer, the refresh checks and the Ministry requests' "already in
--   ParishSoft".
-- * stewardship_ministry_report_v3 and _v5: a stop request's current role names
--   only roles that count.
-- * stewardship_campaign_pointer_v1: a live campaign may change the setting, and no
--   configuration may leave out a Ministry leader role. Its jsonb operators now
--   name pg_catalog's, as every file after 0178 does.
--
-- No table, row, trigger, index or grant changes. CREATE OR REPLACE keeps the owner
-- and grants, and none of these is SECURITY DEFINER. The file ends with a DO block
-- that refuses to commit unless all are installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' owners, grants, rights and settings, compared in the
-- DO block. A transaction-local setting holds them, not a temporary table: the
-- migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0253_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
        ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN (
        'stewardship_campaign_pointer_v1',
        'stewardship_ministry_report_v3',
        'stewardship_ministry_report_v5',
        'stewardship_response_ministry_current_v1',
        'stewardship_response_ministry_held_v1')), true);

-- The form a membership's role is compared in, NULL for no role given. ``role`` is
-- the row's ministryRoleName, or an entry of the campaign's list.
CREATE FUNCTION public.stewardship_ministry_role_key_v1(role jsonb)
    RETURNS text LANGUAGE sql IMMUTABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT CASE WHEN jsonb_typeof(role)='string' THEN
        nullif(public.stewardship_ministry_leader_role_key_v1(role#>>'{}'),'') END
$$;

-- Whether a roster row's role counts as active in its Ministry: the one rule. The
-- caller asks separately whether the row's dates make it current. No list, or no
-- campaign, means every role counts.
CREATE FUNCTION public.stewardship_ministry_role_counts_v1(roster_row jsonb, campaign_values jsonb)
    RETURNS boolean LANGUAGE sql IMMUTABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT NOT EXISTS (SELECT 1 FROM jsonb_array_elements(
            CASE WHEN jsonb_typeof(campaign_values->'ministry_inactive_roles')='array'
                THEN campaign_values->'ministry_inactive_roles' ELSE '[]'::jsonb END) inactive(role)
        WHERE public.stewardship_ministry_role_key_v1(inactive.role) IS NOT DISTINCT FROM
            public.stewardship_ministry_role_key_v1(roster_row->'ministryRoleName'))
$$;

-- The Family form's roster read, and the database's check of its answer.
-- Newest definition before this file: the baseline's (guards.sql).
CREATE OR REPLACE FUNCTION public.stewardship_response_ministry_current_v1(
    source_id uuid, family_id uuid, member_key text, ministry_id integer)
    RETURNS boolean LANGUAGE sql STABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
    -- NULL is unavailable, not a false roster state. Neither a foreign Member
    -- nor an absent catalog record can prove that somebody left a Ministry.
    SELECT CASE WHEN EXISTS (
        SELECT 1 FROM public.stewardship_snapshot_member membership
        JOIN public.stewardship_source_member member ON member.id=membership.payload_id
        JOIN public.stewardship_family_campaign family ON family.family_duid::text=member.family_key
        WHERE membership.snapshot_id=source_id
          AND membership.source_key=stewardship_response_ministry_current_v1.member_key
          AND family.id=stewardship_response_ministry_current_v1.family_id
          AND member.canonical::jsonb->'active'='true'::jsonb
          AND member.canonical::jsonb->'deceased'='false'::jsonb
    ) AND EXISTS (
        SELECT 1 FROM public.stewardship_snapshot_ministry membership
        JOIN public.stewardship_source_ministry ministry ON ministry.id=membership.payload_id
        WHERE membership.snapshot_id=source_id AND membership.source_key=ministry_id::text
          AND ministry.canonical::jsonb->'catalog_present'='true'::jsonb
    ) THEN EXISTS (
        SELECT 1 FROM public.stewardship_snapshot_roster membership
        JOIN public.stewardship_source_roster roster ON roster.id=membership.payload_id
        WHERE membership.snapshot_id=source_id
          AND roster.member_key=stewardship_response_ministry_current_v1.member_key
          AND roster.ministry_key=ministry_id::text AND roster.canonical::jsonb->'current'='true'::jsonb
          AND public.stewardship_ministry_role_counts_v1(roster.canonical::jsonb, (
              SELECT configuration.values FROM public.stewardship_family_campaign answering
              JOIN public.stewardship_campaign campaign ON campaign.id=answering.campaign_id
              JOIN public.stewardship_campaign_configuration configuration
                  ON configuration.id=campaign.active_configuration_id
              WHERE answering.id=stewardship_response_ministry_current_v1.family_id))
    ) ELSE NULL END
$$;

-- The refresh checks' roster read, as of the Ministry roster date. Newest
-- definition before this file: 0189.
CREATE OR REPLACE FUNCTION public.stewardship_response_ministry_held_v1(
    source_id uuid, family_id uuid, member_key text, ministry_id integer, as_of date)
    RETURNS boolean LANGUAGE sql STABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT CASE WHEN evidence.held IS NULL OR as_of IS NULL THEN evidence.held
        ELSE EXISTS (
            SELECT 1 FROM public.stewardship_snapshot_roster membership
            JOIN public.stewardship_source_roster roster ON roster.id=membership.payload_id
            CROSS JOIN LATERAL (SELECT (roster.canonical::jsonb->>'startDate')::date AS starts,
                (roster.canonical::jsonb->>'endDate')::date AS ends) dates
            WHERE membership.snapshot_id=source_id
              AND roster.member_key=stewardship_response_ministry_held_v1.member_key
              AND roster.ministry_key=ministry_id::text
              AND (dates.starts IS NOT NULL OR dates.ends IS NOT NULL)
              AND (dates.starts IS NULL OR dates.starts<=as_of)
              AND (dates.ends IS NULL OR dates.ends>as_of)
              AND public.stewardship_ministry_role_counts_v1(roster.canonical::jsonb, (
                  SELECT configuration.values FROM public.stewardship_family_campaign answering
                  JOIN public.stewardship_campaign campaign ON campaign.id=answering.campaign_id
                  JOIN public.stewardship_campaign_configuration configuration
                      ON configuration.id=campaign.active_configuration_id
                  WHERE answering.id=stewardship_response_ministry_held_v1.family_id))) END
    FROM (SELECT public.stewardship_response_ministry_current_v1(
        source_id,family_id,member_key,ministry_id) AS held) evidence
$$;

-- By Ministry, for live answers and for Testing ones. Newest definition before
-- this file: 0251.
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

-- What a configuration change may do to a campaign. Newest definition before
-- this file: 0175.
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
        IF NEW.restore_review_required AND EXISTS (
            SELECT 1 FROM stewardship_campaign c JOIN stewardship_campaign_configuration old_c ON old_c.id=c.active_configuration_id
            WHERE c.id=target AND old_c.values IS DISTINCT FROM candidate.values
        ) THEN RAISE EXCEPTION 'Restore review holds campaign configuration changes' USING ERRCODE='23514'; END IF;
        IF EXISTS (SELECT 1 FROM stewardship_campaign c JOIN stewardship_campaign_configuration old_c ON old_c.id=c.active_configuration_id
            WHERE c.id=target AND c.structural_locked
              AND (old_c.values - ARRAY['ministry_inactive_roles','name','year_label','content_versions','end_date','artwork','reminder_workgroup','ministry_duids','ministry_leader_roles','share_options']) IS DISTINCT FROM (candidate.values - ARRAY['ministry_inactive_roles','name','year_label','content_versions','end_date','artwork','reminder_workgroup','ministry_duids','ministry_leader_roles','share_options'])) THEN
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

-- Refuse to commit unless everything above is installed as declared.
DO $check$
BEGIN
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND NOT p.prosecdef AND p.provolatile='i' AND p.proacl IS NULL
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND p.oid IN (to_regprocedure('public.stewardship_ministry_role_key_v1(jsonb)'),
              to_regprocedure('public.stewardship_ministry_role_counts_v1(jsonb,jsonb)')))<>2
       OR EXISTS (SELECT 1 FROM (VALUES
            ('"Inactive"'::jsonb,'"Inactive"'::jsonb,false), ('" inactive\u00a0"','"Inactive"',false),
            ('"Interested"','"Inactive"',true), ('null','null',false), ('""','null',false), ('" \t"','null',false),
            ('"No role given"','null',true), ('null','"No role given"',true), ('"Inactive"','null',true)
        ) AS wanted(role, inactive, counts)
        WHERE public.stewardship_ministry_role_counts_v1(jsonb_build_object('ministryRoleName',wanted.role),
            jsonb_build_object('ministry_inactive_roles',jsonb_build_array(wanted.inactive)))
            IS DISTINCT FROM wanted.counts)
       OR public.stewardship_ministry_role_counts_v1('{}','{"ministry_inactive_roles":[null]}') IS DISTINCT FROM false
       OR public.stewardship_ministry_role_counts_v1('{}','{"ministry_inactive_roles":[]}') IS DISTINCT FROM true
       OR public.stewardship_ministry_role_counts_v1('{}','{}') IS DISTINCT FROM true
       OR public.stewardship_ministry_role_counts_v1('{}',NULL) IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'Migration 0253: the rule of the active Ministry roles is not installed as declared';
    END IF;
    IF (SELECT count(*) FROM pg_proc p
        WHERE p.oid IN (
            to_regprocedure('public.stewardship_response_ministry_current_v1(uuid,uuid,text,integer)'),
            to_regprocedure('public.stewardship_response_ministry_held_v1(uuid,uuid,text,integer,date)'))
          AND strpos(p.prosrc,'public.stewardship_ministry_role_counts_v1(roster.canonical::jsonb, (')>0
          AND strpos(p.prosrc,'ON configuration.id=campaign.active_configuration_id')>0)<>2 THEN
        RAISE EXCEPTION 'Migration 0253: a roster read does not ask whether the role counts';
    END IF;
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public'
          AND p.proname IN ('stewardship_ministry_report_v3','stewardship_ministry_report_v5')
          AND strpos(p.prosrc,'public.stewardship_ministry_role_counts_v1(p.canonical::jsonb, x.values)')>0)<>2 THEN
        RAISE EXCEPTION 'Migration 0253: a Ministry report names a role that does not count';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_campaign_pointer_v1()')
          AND strpos(p.prosrc,'ARRAY[''ministry_inactive_roles'',''name'',')>0
          AND strpos(p.prosrc,'A Ministry leader role must count as active')>0) THEN
        RAISE EXCEPTION 'Migration 0253: the campaign pointer function is not installed as declared';
    END IF;
    IF current_setting('stewardship.migration_0253_acl', true) IS DISTINCT FROM (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text, ';' ORDER BY p.proname)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_campaign_pointer_v1',
            'stewardship_ministry_report_v3',
            'stewardship_ministry_report_v5',
            'stewardship_response_ministry_current_v1',
            'stewardship_response_ministry_held_v1')) THEN
        RAISE EXCEPTION 'Migration 0253: a replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
