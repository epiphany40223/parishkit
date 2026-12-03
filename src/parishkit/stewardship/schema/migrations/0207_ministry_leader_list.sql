-- Frozen forward migration file 0207 (the repository-wide file sequence;
-- number assigned centrally): the Ministries page's Leaders and Leaders by
-- Ministry tabs (#2418; admin portal spec, "Ministry leaders tabs"). It is
-- installed by the Django migration that names it in FROZEN_SQL and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. It replaces nothing, so the fresh-install baseline is
-- unchanged: a fresh install runs the baseline, the earlier files and then
-- this.
--
-- The Administrator asked for one place that lists each Ministry leader with
-- the Ministries they lead, and each Ministry with its leaders and whether
-- each is a user. The web login has no grant on Member, contact or roster
-- records; stewardship_ministry_leaders_v1 (the one definition of who leads
-- what) is EXECUTE-able by no login; 0054's stewardship_leaders_without_user_v1
-- lists only the leaders who are not users yet; 0167's address scope answers
-- one address at a time (and would parse the roster once per user); and
-- 0169's coverage gives counts only. This file:
--
--   adds stewardship_ministry_leader_list_v1(text, uuid)
--                                     one row per leader address: the
--                                     address, the Name and Member DUID of
--                                     the leader Member the Name default
--                                     order puts first, and the ascending
--                                     DUIDs of the Ministries the address
--                                     leads, and each leader Member with
--                                     no usable address, with their Name,
--                                     Member DUID and Ministries; for a
--                                     live Administrator session, audited
--                                     (definer; web)
--
-- Who leads what is stewardship_ministry_leaders_v1's answer, read whole,
-- so this file restates no leader rule: the rows are exactly its addresses
-- (lowercased, as the leader scope matches them to a user) and its
-- Ministries, an address several leader Members list getting the union, as
-- its sign-in scope does. The only other read is each leader Member's
-- "Last, first" name and whether it heads its household, from the snapshot
-- the leaders came from, to choose the Member that names an address in the
-- Users page's Name default order (no blank name first, then a head of
-- household, then the name, then the Member DUID), as 0054's import table
-- does. Whether an address is a user is the page's to say from the users it
-- already reads: every user's role (Ministry leader, Staff or Administrator)
-- gives a Ministry scope, so a user's row here is what
-- stewardship_address_leader_scope_v1 answers for that address, and a
-- PostgreSQL test pins the two (and the other rows to the import table's).
--
-- Both tabs also name the leaders whose contact record lists no usable
-- address, so the Administrator can fix them in ParishSoft (Administrator,
-- 2026-12-02), and Leaders by Ministry tells a Ministry ParishSoft lists
-- no leader for from one whose leaders list no usable address ("No leader
-- in ParishSoft" against "No leader with a usable email in ParishSoft").
-- The leaders definition drops a leader Member without an address, so that
-- one answer reads the leader Members as 0054's import table reads them to
-- count the leaders with no usable email (its "unreachable", as 0179 last
-- redefined it): 0042's joins and conditions with the contact record
-- optional, and a valid address of 3 to 254 characters. It returns each
-- such Member's "Last, first" name, Member DUID and Ministries (never an
-- address: it has none), and a PostgreSQL test pins its Members to that
-- count.
--
-- The caller passes its Admin session's key and its correlation ID, as
-- 0054's leaders read does, and the definer refuses (SQLSTATE 42501) under
-- the same rule: the key's digest (0057) names a session that is not
-- revoked, before its deadline, within the 60-minute idle limit and begun
-- after the latest offline Admin-access recovery, whose user is an
-- Administrator now (stewardship_export_authorized_v1(actor, true)). It
-- takes no address or Ministry, so it is not an oracle: every call answers
-- the same rows for the current data, and each records one
-- ministry_leaders_listed audit event (the reader and the number of rows,
-- never an address). Against a compromised web login that can pass a live
-- Administrator session key (#995), what it discloses is what the page
-- shows an Administrator. Like 0054's read it has no rate cap: one call
-- already returns everything. The answer is {"leaders": [{"email", "name",
-- "member_duid", "ministries"}, ...], "no_email": [{"name", "member_duid",
-- "ministries"}, ...]}, leaders in address order, no_email in Member DUID
-- order and Ministry DUIDs ascending; no current campaign with Ministries,
-- or no promoted data, means no rows. The audit count is both kinds of
-- row. Web gets EXECUTE
-- through `database-grants` (runtime_grants.LEADER_LIST_FUNCTION).
-- Reversing needs its own forward migration.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

CREATE FUNCTION public.stewardship_ministry_leader_list_v1(admin_session text, correlation uuid)
    RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    actor uuid;
    answer jsonb;
    current_values jsonb; current_snapshot uuid;
    leader_keys text[];
    no_email jsonb := '[]'::jsonb;
    event uuid := gen_random_uuid();
BEGIN
    -- Who asks: a live Admin session whose user is an Administrator now,
    -- exactly as stewardship_leaders_without_user_v1 decides it.
    SELECT login.principal_id INTO actor
    FROM public.stewardship_portal_session login
    WHERE login.session_id=public.stewardship_admin_session_key_v1(admin_session) AND login.revoked_at IS NULL
      AND login.expires_at>clock_timestamp()
      AND login.last_activity_at>clock_timestamp()-interval '60 minutes'
      AND NOT EXISTS (SELECT 1 FROM public.stewardship_admin_revocation r
                      WHERE r.created_at>login.created_at);
    IF actor IS NULL OR correlation IS NULL
       OR NOT public.stewardship_export_authorized_v1(actor, true) THEN
        RAISE EXCEPTION 'Ministry leader list requires a live Administrator session'
            USING ERRCODE='42501';
    END IF;
    -- One statement, so the leaders and the names come from one snapshot:
    -- the leaders definition once (it parses the current roster), then the
    -- few leader Members' own records by key.
    WITH leaders AS MATERIALIZED (
        SELECT DISTINCT leader.email, leader.ministry_duid, leader.member_duid
        FROM public.stewardship_ministry_leaders_v1() leader
    ), members AS MATERIALIZED (
        -- Each leader Member's "Last, first" name and whether it heads its
        -- household, as 0054's people step words them.
        SELECT wanted.member_duid,
            concat_ws(', ',
                nullif(btrim(member.canonical::jsonb->>'lastName'), ''),
                nullif(btrim(member.canonical::jsonb->>'firstName'), '')) AS name,
            EXISTS (SELECT 1 FROM jsonb_array_elements_text(
                        CASE WHEN jsonb_typeof(family.canonical::jsonb->'active_head_duids')='array'
                            THEN family.canonical::jsonb->'active_head_duids' END) head(duid)
                    WHERE head.duid=member.source_key) AS head
        FROM (SELECT DISTINCT leaders.member_duid FROM leaders
              WHERE leaders.member_duid IS NOT NULL) wanted
        CROSS JOIN public.stewardship_source_current pointer
        JOIN public.stewardship_snapshot_member mm
            ON mm.snapshot_id=pointer.snapshot_id AND mm.source_key=wanted.member_duid::text
        JOIN public.stewardship_source_member member ON member.id=mm.payload_id
        LEFT JOIN public.stewardship_snapshot_family fm
            ON fm.snapshot_id=pointer.snapshot_id AND fm.source_key=member.family_key
        LEFT JOIN public.stewardship_source_family family ON family.id=fm.payload_id
        WHERE pointer.singleton
    ), ranked AS (
        -- The Member that names each address: the Users page's Name default
        -- order, as 0054's ranked step orders it.
        SELECT pairs.email, coalesce(members.name, '') AS name, pairs.member_duid,
            row_number() OVER (
                PARTITION BY pairs.email
                ORDER BY coalesce(members.name, '')='', coalesce(members.head, false) DESC,
                    coalesce(members.name, ''), pairs.member_duid NULLS LAST) AS position
        FROM (SELECT DISTINCT leaders.email, leaders.member_duid FROM leaders) pairs
        LEFT JOIN members ON members.member_duid=pairs.member_duid
    )
    SELECT jsonb_build_object('leaders', coalesce(jsonb_agg(jsonb_build_object(
            'email', ranked.email, 'name', ranked.name,
            'member_duid', ranked.member_duid,
            'ministries', (SELECT jsonb_agg(DISTINCT leaders.ministry_duid
                                            ORDER BY leaders.ministry_duid)
                           FROM leaders WHERE leaders.email=ranked.email))
        ORDER BY ranked.email), '[]'::jsonb))
      INTO answer
    FROM ranked WHERE ranked.position=1;
    -- The Ministries a leader Member with no usable address leads, read as
    -- 0054's import table reads its leader Members (0179's body): the
    -- current campaign asking about Ministries and the promoted snapshot,
    -- then the roster once.
    SELECT campaign.values, pointer.snapshot_id
      INTO current_values, current_snapshot
    FROM public.stewardship_system_configuration runtime
    JOIN public.stewardship_campaign_configuration campaign
        ON campaign.record_id=runtime.current_campaign_id
       AND campaign.configuration_id=runtime.active_configuration_id
    CROSS JOIN public.stewardship_source_current pointer
    WHERE pointer.singleton AND campaign.values->'modules' OPERATOR(pg_catalog.?) 'ministry';
    IF current_snapshot IS NOT NULL THEN
        SELECT array_agg(DISTINCT public.stewardship_ministry_leader_role_key_v1(role.name))
          INTO leader_keys
        FROM jsonb_array_elements_text(
            public.stewardship_ministry_leader_roles_v1(current_values)) role(name);
        WITH roster AS MATERIALIZED (
            SELECT payload.member_key, payload.ministry_key, payload.canonical::jsonb AS doc
            FROM public.stewardship_snapshot_roster rm
            JOIN public.stewardship_source_roster payload ON payload.id=rm.payload_id
            WHERE rm.snapshot_id=current_snapshot
        ), labels AS MATERIALIZED (
            SELECT DISTINCT roster.doc->>'ministryRoleName' AS label FROM roster
        ), leader_labels AS MATERIALIZED (
            SELECT labels.label FROM labels
            WHERE public.stewardship_ministry_leader_role_key_v1(labels.label)=ANY(leader_keys)
        ), held AS MATERIALIZED (
            SELECT roster.member_key, roster.ministry_key
            FROM roster JOIN leader_labels ON leader_labels.label=roster.doc->>'ministryRoleName'
            WHERE roster.doc->'schema_version'='1'::jsonb
              AND roster.doc->'current'='true'::jsonb
        ), led AS MATERIALIZED (
            -- 0042's joins and conditions, with the contact record optional,
            -- and the Member's DUID and "Last, first" name as 0054 words it.
            SELECT duid.ministry AS ministry_duid, member.source_key AS member_key,
                concat_ws(', ',
                    nullif(btrim(parsed.member_doc->>'lastName'), ''),
                    nullif(btrim(parsed.member_doc->>'firstName'), '')) AS name,
                CASE WHEN contact.canonical::jsonb->'schema_version'='1'::jsonb
                     AND jsonb_typeof(contact.canonical::jsonb->'emails')='array'
                    THEN contact.canonical::jsonb->'emails' ELSE '[]'::jsonb END AS emails
            FROM held
            JOIN public.stewardship_snapshot_member mm
                ON mm.snapshot_id=current_snapshot AND mm.source_key=held.member_key
            JOIN public.stewardship_source_member member ON member.id=mm.payload_id
            JOIN public.stewardship_snapshot_family fm
                ON fm.snapshot_id=current_snapshot AND fm.source_key=member.family_key
            JOIN public.stewardship_source_family family ON family.id=fm.payload_id
            JOIN public.stewardship_snapshot_ministry tm
                ON tm.snapshot_id=current_snapshot AND tm.source_key=held.ministry_key
            JOIN public.stewardship_source_ministry ministry ON ministry.id=tm.payload_id
            LEFT JOIN public.stewardship_snapshot_contact cm
                ON cm.snapshot_id=current_snapshot AND cm.source_key='member:' || member.source_key
            LEFT JOIN public.stewardship_source_contact contact ON contact.id=cm.payload_id
            CROSS JOIN LATERAL (SELECT member.canonical::jsonb AS member_doc,
                family.canonical::jsonb AS family_doc,
                ministry.canonical::jsonb AS ministry_doc) parsed
            CROSS JOIN LATERAL (SELECT CASE WHEN ministry.source_key ~ '^[0-9]{1,10}$'
                THEN ministry.source_key::bigint END AS ministry) duid
            WHERE parsed.member_doc->'schema_version'='1'::jsonb
              AND parsed.family_doc->'schema_version'='1'::jsonb
              AND parsed.ministry_doc->'schema_version'='1'::jsonb
              AND parsed.member_doc->'active'='true'::jsonb
              AND parsed.family_doc->'active'='true'::jsonb
              AND parsed.ministry_doc->'catalog_present'='true'::jsonb
              AND duid.ministry BETWEEN 1 AND 2147483647
              AND current_values->'ministry_duids' OPERATOR(pg_catalog.@>) jsonb_build_array(duid.ministry)
        )
        -- A Member lists the same addresses on every Ministry it leads, so
        -- a row with no valid address is a Member the import table counts:
        -- one entry per such Member, with every Ministry it leads.
        SELECT coalesce(jsonb_agg(jsonb_build_object(
                'name', unreached.name, 'member_duid', unreached.member_duid,
                'ministries', unreached.ministries)
                ORDER BY unreached.member_duid, unreached.member_key), '[]'::jsonb)
          INTO no_email
        FROM (SELECT led.member_key, min(led.name) AS name,
                  CASE WHEN led.member_key ~ '^[0-9]{1,10}$'
                      THEN led.member_key::bigint END AS member_duid,
                  jsonb_agg(DISTINCT led.ministry_duid ORDER BY led.ministry_duid) AS ministries
              FROM led
              WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(led.emails) listed(value)
                  WHERE listed.value->'valid'='true'::jsonb
                    AND jsonb_typeof(listed.value->'value')='string'
                    AND length(btrim(listed.value->>'value')) BETWEEN 3 AND 254)
              GROUP BY led.member_key) unreached;
    END IF;
    answer := answer || jsonb_build_object('no_email', no_email);
    -- The trace: who listed and how many rows came back (both kinds),
    -- never an address or a name.
    INSERT INTO public.stewardship_audit_event(
        id,created_at,actor_id,correlation_id,event_type,subject_id,ownership_scope)
    VALUES(event,clock_timestamp(),actor,correlation,'ministry_leaders_listed',NULL,'deployment');
    INSERT INTO public.stewardship_audit_context(
        id,created_at,actor_id,correlation_id,event_id,actor_kind,schema,context)
    VALUES(gen_random_uuid(),clock_timestamp(),actor,correlation,event,'portal_user','action',
        jsonb_build_object('outcome','succeeded',
            'count',jsonb_array_length(answer->'leaders')+jsonb_array_length(no_email)));
    RETURN answer;
END
$$;
-- Stated again on its own, as every definer is.
ALTER FUNCTION public.stewardship_ministry_leader_list_v1(text, uuid) SECURITY DEFINER;
REVOKE ALL ON FUNCTION public.stewardship_ministry_leader_list_v1(text, uuid) FROM PUBLIC;

-- Refuse to commit unless everything above is installed as declared.
DO $check$
BEGIN
    -- The one definer: SECURITY DEFINER, the fixed search_path, no EXECUTE
    -- for PUBLIC, its two arguments and jsonb answer, the digest session,
    -- recovery and Administrator checks, the one leaders definition, the
    -- no-email Ministries, the audit event, and no other overload.
    IF NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='public' AND p.proname='stewardship_ministry_leader_list_v1'
              AND p.prosecdef AND NOT p.proretset AND p.provolatile='v'
              AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
              AND NOT has_function_privilege('public', p.oid, 'EXECUTE')
              AND pg_get_function_identity_arguments(p.oid)
                  ='admin_session text, correlation uuid'
              AND pg_get_function_result(p.oid)='jsonb'
              AND p.prosrc LIKE '%WHERE login.session_id=public.stewardship_admin_session_key_v1(admin_session) AND login.revoked_at IS NULL%'
              AND p.prosrc LIKE '%WHERE r.created_at>login.created_at);%'
              AND p.prosrc LIKE '%OR NOT public.stewardship_export_authorized_v1(actor, true) THEN%'
              AND p.prosrc LIKE '%FROM public.stewardship_ministry_leaders_v1() leader%'
              AND p.prosrc LIKE '%answer := answer || jsonb_build_object(''no_email'', no_email);%'
              AND p.prosrc LIKE '%VALUES(event,clock_timestamp(),actor,correlation,''ministry_leaders_listed'',NULL,''deployment'');%')
       OR (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
           WHERE n.nspname='public' AND p.proname='stewardship_ministry_leader_list_v1')<>1
       OR to_regprocedure('public.stewardship_ministry_leaders_v1()') IS NULL
       OR to_regprocedure('public.stewardship_admin_session_key_v1(text)') IS NULL THEN
        RAISE EXCEPTION 'Migration 0207: the Ministry leader list definer is not installed as declared';
    END IF;
END
$check$;
