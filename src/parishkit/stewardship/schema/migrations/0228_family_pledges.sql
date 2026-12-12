-- Frozen forward migration file 0228 (the repository-wide file sequence):
-- the Family pledges designation (#3018; overview spec "Family pledges
-- designation", data spec "Administration user and policy"). This file is
-- installed by the Django migration that names it in FROZEN_SQL and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest and checks that its copy of each replaced baseline
-- function equals the fresh-install baseline's. Reversing needs its own
-- forward migration.
--
-- One Family's pledge, and its code and Open form, are for Administrators
-- (always, by role) and for Staff users an Administrator designates. A users
-- configuration marks a designated Staff user with "pledges": true. This
-- file:
--   adds stewardship_address_rule.pledges     false by default, true only on
--                                              a staff row
--                                              (address_rule_pledges)
--   creates stewardship_pledges_authorized_v1  whether a current, enabled
--                                              portal user holds the
--                                              designation now: an
--                                              Administrator, or a designated
--                                              Staff user (invoker, granted
--                                              to no login: it reads what
--                                              stewardship_export_authorized_v1
--                                              reads)
--   replaces stewardship_policy_projection_v1  a user row's projection
--                                              carries the YAML key
--            stewardship_export_request_authorized_v1
--                                              the financial, Family
--                                              directory and postal requests
--                                              need the designation, and a
--                                              timeline file needs it when
--                                              its requester held it under
--                                              the request's configuration
--            stewardship_financial_export_capture_v1,
--            stewardship_directory_export_capture_v1
--                                              each capture needs it
--            stewardship_pledge_review_guard_v1
--                                              a pledge decision needs it
--            stewardship_family_assisted_login_v1
--                                              Open form's sign-in needs it
--                                              (still SECURITY DEFINER)
-- Each replaced body is its latest copy (functions.sql, ministry_exports.sql,
-- financial_reports.sql and directory_reports.sql for the baseline ones;
-- 0181 and 0215 for the two migration-owned ones) with only that change,
-- and the jsonb operators named from pg_catalog. Each keeps its role
-- check beside the new one, since earlier migrations' checks read it.
-- Nobody is designated: an
-- existing user row keeps false. Every statement can run again, so the
-- users-swap closure tests may reinstall the file whole once the new
-- function is dropped. The file ends with a DO block that refuses to commit
-- unless it is installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' grants before the replacement, compared in the DO
-- block. A transaction-local setting holds them, not a temporary table: the
-- migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0228_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default'), ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_policy_projection_v1',
        'stewardship_export_request_authorized_v1','stewardship_financial_export_capture_v1',
        'stewardship_directory_export_capture_v1','stewardship_pledge_review_guard_v1',
        'stewardship_family_assisted_login_v1')), true);

ALTER TABLE "stewardship_address_rule" ADD COLUMN IF NOT EXISTS "pledges" boolean DEFAULT false NOT NULL;
ALTER TABLE "stewardship_address_rule" DROP CONSTRAINT IF EXISTS "address_rule_pledges";
-- NULL-safe: a sign-in rule's NULL role must not pass the check.
ALTER TABLE "stewardship_address_rule" ADD CONSTRAINT "address_rule_pledges" CHECK ((NOT "pledges" OR COALESCE("role", '') = 'staff'));

CREATE FUNCTION public.stewardship_pledges_authorized_v1(user_uuid uuid) RETURNS boolean
    LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    SELECT coalesce((SELECT a.roles OPERATOR(pg_catalog.?) 'administrator'
            OR (a.pledges AND a.roles OPERATOR(pg_catalog.?) 'staff')
        FROM stewardship_portal_user u CROSS JOIN stewardship_system_configuration r
        JOIN stewardship_address_rule a ON a.configuration_id=r.active_configuration_id
            AND a.email=lower(u.email)
        WHERE u.id=user_uuid AND NOT u.disabled),false)
$$;

-- stewardship_policy_projection_v1, 0161_report_conversion.sql's body with
-- the designation (that baseline copy is schema/functions.sql's).
CREATE OR REPLACE FUNCTION public.stewardship_policy_projection_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE
    expected jsonb;
    actual jsonb;
    config uuid;
    record uuid;
    parent public.stewardship_address_rule%ROWTYPE;
BEGIN
    IF TG_TABLE_NAME = 'stewardship_address_grant' THEN
        SELECT * INTO parent FROM public.stewardship_address_rule
        WHERE id = NEW.rule_id;
        config := parent.configuration_id;
        record := parent.record_id;
    ELSE
        config := NEW.configuration_id;
        record := NEW.record_id;
    END IF;
    SELECT item->'values' INTO expected
    FROM public.stewardship_configuration_version version,
        jsonb_array_elements(version.canonical_document->'sections'->'login_rules') item
    WHERE version.id = config AND version.validation_schema IN ('foundation-policy-v2', 'campaign-foundation-v3', 'bootstrap-policy-v1', 'bootstrap-users-v10', 'ministry-activity-v4', 'campaign-content-v5', 'source-cadence-v8', 'users-v10', 'campaign-series-v11', 'campaign-series-v12')
        AND item->>'id' = record::text;
    IF expected IS NULL THEN
        RAISE EXCEPTION 'Policy projection requires matching YAML record'
            USING ERRCODE = '23514';
    END IF;
    IF TG_TABLE_NAME = 'stewardship_domain_rule' THEN
        actual := jsonb_build_object('kind', 'domain', 'domain', NEW.domain,
            'roles', NEW.roles);
        IF NEW.domain <> lower(NEW.domain) OR NEW.domain = 'gmail.com'
           OR NEW.roles = '[]'::jsonb
           OR NOT NEW.roles OPERATOR(pg_catalog.<@) '["staff", "ministry_leader"]'::jsonb THEN
            RAISE EXCEPTION 'Invalid hosted domain grant' USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'stewardship_address_rule'
          AND to_jsonb(NEW)->>'role' IS NOT NULL THEN
        -- A user (#952): its YAML entry is the email, Name and role. The
        -- cumulative roles follow from the role (address_rule_shape). The
        -- test reads role through to_jsonb: PL/pgSQL does not short-circuit
        -- AND, and this trigger also fires on tables without that column.
        actual := jsonb_build_object('kind', 'user', 'email', NEW.email,
            'name', NEW.name, 'role', NEW.role);
        -- The Family pledges designation (#3018, migration 0228): the YAML
        -- entry has "pledges": true exactly when the column is set; a user
        -- without it has no key. Read through to_jsonb, as role is.
        IF coalesce((to_jsonb(NEW)->>'pledges')::boolean, false) THEN
            actual := actual || '{"pledges": true}'::jsonb;
        END IF;
        IF NEW.email <> lower(btrim(NEW.email)) THEN
            RAISE EXCEPTION 'Invalid user' USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'stewardship_address_rule' THEN
        actual := jsonb_build_object('kind', 'address', 'email', NEW.email,
            'roles', NEW.roles, 'creation_origin', NEW.creation_origin,
            'creation_operation', NEW.creation_operation);
        expected := expected - 'grants';
        IF NEW.email <> lower(NEW.email)
           OR NEW.creation_origin NOT IN ('manual', 'chair-seed')
           OR NOT NEW.roles OPERATOR(pg_catalog.<@)
               '["administrator", "staff", "ministry_leader"]'::jsonb THEN
            RAISE EXCEPTION 'Invalid address grant' USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'stewardship_address_grant' THEN
        actual := NEW.origins;
        expected := expected->'grants'->NEW.role;
        IF expected IS NULL OR NEW.origins = '{}'::jsonb
           OR NEW.role NOT IN ('administrator', 'staff', 'ministry_leader')
           OR (NEW.origins OPERATOR(pg_catalog.?) 'chair-seed'
               AND NEW.role <> 'ministry_leader') THEN
            RAISE EXCEPTION 'Invalid grant provenance' USING ERRCODE = '23514';
        END IF;
    ELSE
        actual := jsonb_build_object('kind', 'assignment', 'email', NEW.email,
            'ministry_duid', NEW.ministry_duid, 'source', NEW.source,
            'operation_id', NEW.operation_id);
        IF NEW.email <> lower(NEW.email) OR NEW.source NOT IN ('manual', 'chair-seed')
           OR NEW.ministry_duid < 1 THEN
            RAISE EXCEPTION 'Invalid ministry assignment' USING ERRCODE = '23514';
        END IF;
    END IF;
    IF actual IS DISTINCT FROM expected THEN
        RAISE EXCEPTION 'Policy projection differs from YAML' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

-- stewardship_export_request_authorized_v1, 0144_staff_timeline_export.sql's
-- body with the designation (schema/ministry_exports.sql's copy).
CREATE OR REPLACE FUNCTION public.stewardship_export_request_authorized_v1(user_uuid uuid, request stewardship_export_request)
RETURNS boolean LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    SELECT (user_uuid=request.requester_id OR stewardship_export_authorized_v1(user_uuid,true))
        AND CASE WHEN request.report='ministry' THEN
            stewardship_ministry_scope_authorized_v1(user_uuid,request.authorization_scope)
        WHEN request.report='family_timeline' THEN
            -- One Family's full timeline is the page's view of Administrators
            -- and Staff (#1799), for the requester as for anyone else. A file
            -- requested by someone who held the Family pledges designation
            -- (#3018, migration 0228) under the configuration it was
            -- requested under may hold the Family's code and pledge lines,
            -- so it then needs the designation now too: a requester who
            -- loses it can no longer download it. (The role check stays
            -- last: migration 0144's check reads it beside campaign_archive.)
            (stewardship_pledges_authorized_v1(user_uuid) OR NOT EXISTS(
                SELECT 1 FROM stewardship_portal_user u
                JOIN stewardship_address_rule a
                    ON a.configuration_id=request.configuration_id AND a.email=lower(u.email)
                WHERE u.id=request.requester_id
                  AND (a.roles OPERATOR(pg_catalog.?) 'administrator'
                      OR (a.pledges AND a.roles OPERATOR(pg_catalog.?) 'staff'))))
            AND stewardship_export_authorized_v1(user_uuid)
        WHEN request.report='campaign_archive' THEN
            -- The campaign archive workbook holds each Family's giving
            -- (migration 0084): Administrators only, as Past campaigns.
            stewardship_export_authorized_v1(user_uuid,true)
        WHEN request.report IN ('financial','family_directory','postal_outreach') THEN
            -- Each Family's pledge, or each Family's code (#3018, migration
            -- 0228): the Family pledges designation, for the requester as
            -- for anyone else, so a requester who loses it can no longer
            -- download an earlier file. (After campaign_archive: migration
            -- 0144's check reads the two arms before it as adjacent.)
            stewardship_pledges_authorized_v1(user_uuid)
        ELSE stewardship_export_authorized_v1(user_uuid) END
$$;

-- stewardship_financial_export_capture_v1, 0109_point_in_time_exports.sql's
-- body with the designation (schema/financial_reports.sql's copy).
CREATE OR REPLACE FUNCTION public.stewardship_financial_export_capture_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    -- An ended export's discard (#1398, migration 0109), run as the schema
    -- owner, may clear the document; nothing else is ever changed.
    IF TG_OP='UPDATE' AND stewardship_export_capture_cleared_v1(
           TG_RELID,to_jsonb(OLD),to_jsonb(NEW)) THEN
        RETURN NEW;
    END IF;
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Financial export snapshots are immutable' USING ERRCODE='23514';
    END IF;
    PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,false);
    -- Each Family's pledge is for Administrators and Staff with the Family
    -- pledges designation (#3018, migration 0228); a Ministry leader or an
    -- undesignated Staff member never captures it, whatever the
    -- application asked. The role check stays, as earlier migrations'
    -- checks read it.
    IF NOT stewardship_export_authorized_v1(NEW.actor_id)
       OR NOT stewardship_pledges_authorized_v1(NEW.actor_id)
       OR NOT stewardship_export_admitted_v1(NEW.campaign_id,true)
       OR current_user='pk_stewardship_worker'
       OR NOT EXISTS(SELECT 1 FROM stewardship_system_configuration
           WHERE active_configuration_id=NEW.configuration_id)
    THEN RAISE EXCEPTION 'Financial export capture is unavailable' USING ERRCODE='23514'; END IF;
    NEW.created_at:=statement_timestamp();
    NEW.document:=stewardship_financial_report_v1(NEW.campaign_id,NEW.parameters,NULL,NULL);
    IF NEW.document IS NULL OR NEW.document OPERATOR(pg_catalog.?|) ARRAY['disabled','unavailable'] THEN
        RAISE EXCEPTION 'Financial export inputs are unavailable' USING ERRCODE='23514';
    END IF;
    NEW.source_id:=(NEW.document->'metadata'->>'source_id')::uuid;
    NEW.row_count:=(NEW.document->>'total')::integer;
    RETURN NEW;
END $$;

-- stewardship_directory_export_capture_v1, 0109_point_in_time_exports.sql's
-- body with the designation (schema/directory_reports.sql's copy).
CREATE OR REPLACE FUNCTION public.stewardship_directory_export_capture_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE postal boolean; phones boolean;
BEGIN
    -- An ended export's discard (#1398, migration 0109), run as the schema
    -- owner, may clear the document; nothing else is ever changed.
    IF TG_OP='UPDATE' AND stewardship_export_capture_cleared_v1(
           TG_RELID,to_jsonb(OLD),to_jsonb(NEW)) THEN
        RETURN NEW;
    END IF;
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Directory export snapshots are immutable' USING ERRCODE='23514';
    END IF;
    PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,false);
    -- Both files hold each Family's code: Administrators and Staff with the
    -- Family pledges designation only (#3018, migration 0228). The role
    -- check stays, as earlier migrations' checks read it.
    IF NOT stewardship_export_authorized_v1(NEW.actor_id)
       OR NOT stewardship_pledges_authorized_v1(NEW.actor_id)
       OR NOT stewardship_export_admitted_v1(NEW.campaign_id,true)
       OR current_user='pk_stewardship_worker'
       OR NOT EXISTS(SELECT 1 FROM stewardship_system_configuration
           WHERE active_configuration_id=NEW.configuration_id)
    THEN RAISE EXCEPTION 'Directory export capture is unavailable' USING ERRCODE='23514'; END IF;
    NEW.created_at:=statement_timestamp();
    NEW.document:=stewardship_directory_report_v2(NEW.campaign_id,NEW.parameters);
    IF NEW.document IS NULL THEN
        RAISE EXCEPTION 'Directory export inputs are unavailable' USING ERRCODE='23514';
    END IF;
    NEW.source_id:=(NEW.document->'metadata'->>'source_id')::uuid;
    NEW.row_count:=(NEW.document->>'total')::integer;
    -- Keep only the private contact columns the requested file renders
    -- (#388 L6; reports.directory_documents): the postal mail merge uses the
    -- address, and the code list uses phones only for reach 'neither' and the
    -- envelope number (#933). The keys stay, emptied, so the document keeps
    -- its shape; heads (names and head emails) are in both.
    postal:=coalesce((NEW.parameters->>'postal')::boolean,false);
    phones:=NOT postal AND NEW.parameters->'filters'->>'reach' IS NOT DISTINCT FROM 'neither';
    NEW.document:=jsonb_set(NEW.document,'{rows}',coalesce((SELECT jsonb_agg(
        e.r||CASE WHEN postal THEN jsonb_build_object('envelope',NULL) ELSE '{}'::jsonb END
           ||CASE WHEN postal THEN '{}'::jsonb ELSE jsonb_build_object('address','{}'::jsonb) END
           ||CASE WHEN phones THEN '{}'::jsonb ELSE jsonb_build_object('phones','[]'::jsonb) END
        ORDER BY e.ordinal)
        FROM jsonb_array_elements(NEW.document->'rows') WITH ORDINALITY e(r,ordinal)),
        '[]'::jsonb));
    RETURN NEW;
END $$;

-- stewardship_pledge_review_guard_v1, 0181_pledge_share_methods.sql's body
-- with the designation.
CREATE OR REPLACE FUNCTION public.stewardship_pledge_review_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE family public.stewardship_family_campaign%ROWTYPE;
    response public.stewardship_submission%ROWTYPE;
    prior public.stewardship_pledge_review%ROWTYPE;
    item record; offered boolean; shares_ok boolean;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'Pledge reviews are immutable' USING ERRCODE='23514';
    END IF;
    -- The writers' order, which the Family submit holds too: the item read
    -- below cannot change before this transaction commits.
    IF NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
        AND locktype='advisory' AND classid=736220 AND objid=1 AND objsubid=2
        AND mode='ExclusiveLock' AND granted) THEN
        RAISE EXCEPTION 'Pledge review requires ordered admission' USING ERRCODE='23514';
    END IF;
    SELECT * INTO family FROM public.stewardship_family_campaign WHERE id=NEW.family_id;
    SELECT * INTO response FROM public.stewardship_submission WHERE id=NEW.submission_id;
    SELECT * INTO item FROM public.stewardship_pledge_stages_v1(
        family.campaign_id,NEW.family_id);
    SELECT * INTO prior FROM public.stewardship_pledge_review WHERE id=item.review_id;
    -- Whether the item's stage offers the row's action. (Computed here: a
    -- CASE inside the IF below would end its condition at the first THEN.)
    offered:=CASE NEW.action
        WHEN 'accept' THEN item.stage IN ('to_review','conflict')
        WHEN 'edit' THEN item.stage IN ('to_review','conflict')
        WHEN 'ignore' THEN item.stage IN ('to_review','conflict')
        WHEN 'back_to_review' THEN CASE
            -- Undoing a decision clears it; reopening an ignored pledge
            -- takes an optional note, as any decision does (#1889).
            WHEN item.stage='to_enter_by_hand' THEN NEW.decision IS NULL
            WHEN item.stage='ignored' THEN NEW.decision IS NULL
            -- Undoing a terminal step (#1840) needs a reason and removes
            -- only the step: the decision its rows keep in force, with its
            -- values and share methods (#2177), stays (To enter by hand);
            -- with none behind it (a pledge ParishSoft already held) it
            -- keeps none (To review).
            WHEN item.stage IN ('entered_by_hand','entered_incorrectly','confirmed')
                THEN NEW.note ~ '\S' AND CASE
                    WHEN item.base_stage IN ('to_enter_by_hand','entered_by_hand')
                        THEN NEW.decision IS NOT NULL
                            AND ROW(NEW.decision,NEW.reviewed_annual_pledge,
                                NEW.reviewed_frequency,NEW.reviewed_shares)
                            IS NOT DISTINCT FROM
                            ROW(prior.decision,prior.reviewed_annual_pledge,
                                prior.reviewed_frequency,prior.reviewed_shares)
                    WHEN item.base_stage='to_review' THEN NEW.decision IS NULL
                    ELSE false END
            ELSE false END
        -- The mark carries the decision in force, its values and its share
        -- methods (#2177).
        WHEN 'entered_by_hand' THEN item.stage='to_enter_by_hand'
            AND ROW(NEW.decision,NEW.reviewed_annual_pledge,NEW.reviewed_frequency,
                NEW.reviewed_shares)
                IS NOT DISTINCT FROM
                ROW(prior.decision,prior.reviewed_annual_pledge,prior.reviewed_frequency,
                    prior.reviewed_shares)
        ELSE false END;
    -- An Edit's share methods (#2177), as the Family form stores them: an
    -- object of option ids, each with its Other text within the form's
    -- 2,000-character limit ("" for a method without text), and never the
    -- Family's own share methods, which NULL already carries. Rows that
    -- carry a decision forward are compared with it above. (Computed here,
    -- as above; jsonb_each reads only an object.)
    shares_ok:=CASE
        WHEN NEW.reviewed_shares IS NULL THEN true
        WHEN NEW.action<>'edit' THEN true
        WHEN jsonb_typeof(NEW.reviewed_shares)<>'object' THEN false
        ELSE NOT EXISTS (SELECT 1 FROM jsonb_each(NEW.reviewed_shares) e
                WHERE jsonb_typeof(e.value)<>'string'
                   OR length(e.value #>> '{}')>2000)
            AND NEW.reviewed_shares IS DISTINCT FROM
                public.stewardship_pledge_answer_v1(response.answers,
                    response.annual_pledge)->'shares' END;
    IF family.id IS NULL OR response.id IS NULL OR item.family_id IS NULL
       -- The Family's current live response, and the item's next version.
       OR item.submission_id IS DISTINCT FROM NEW.submission_id
       OR NEW.sequence IS DISTINCT FROM item.sequence+1
       -- An Administrator, or a Staff member with the Family pledges
       -- designation (#3018, migration 0228); a Ministry leader never
       -- decides on a pledge. The role check stays, as earlier
       -- migrations' checks read it.
       OR NOT public.stewardship_export_authorized_v1(NEW.actor_id,false)
       OR NOT public.stewardship_pledges_authorized_v1(NEW.actor_id)
       OR NOT public.stewardship_export_admitted_v1(family.campaign_id,true)
       OR length(NEW.note)>2000
       -- A mark records ParishSoft's upcoming-year amount from the current
       -- snapshot, or none (#1704); pledge_review_mark_shape keeps it to
       -- marks. A known amount is never NULL, even where the snapshot has
       -- none to compare with.
       OR (NEW.marked_pledge_known AND (NEW.marked_pledge IS NULL
           OR NEW.marked_pledge IS DISTINCT FROM
           public.stewardship_pledge_upcoming_v1(
               (SELECT c.snapshot_id FROM public.stewardship_source_current c
                WHERE c.singleton),family.campaign_id,family.family_duid)))
       OR NOT coalesce(offered,false)
       OR NOT coalesce(shares_ok,false)
    THEN RAISE EXCEPTION 'Pledge review lacks current authority, version or state'
        USING ERRCODE='23514'; END IF;
    -- The answer decided on, the item's A after the row and the attribution
    -- time are database-owned.
    NEW.answer:=public.stewardship_pledge_answer_v1(response.answers,response.annual_pledge);
    NEW.baseline_pledge:=item.next_baseline;
    NEW.created_at:=statement_timestamp();
    RETURN NEW;
END $$;

-- stewardship_family_assisted_login_v1, 0215_testing_credentials.sql's body
-- with the designation; CREATE OR REPLACE resets SECURITY DEFINER, so the
-- alter follows.
CREATE OR REPLACE FUNCTION public.stewardship_family_assisted_login_v1(session_key character varying, family_uuid uuid, correlation uuid, code_digests jsonb, admin_session uuid) RETURNS uuid
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE
    runtime_row public.stewardship_system_configuration;
    campaign_row public.stewardship_campaign;
    config_row public.stewardship_campaign_configuration;
    credential_row public.stewardship_campaign_credentials;
    admin_row public.stewardship_portal_session;
    link_epoch uuid;
    testing boolean;
    epoch uuid;
    matched uuid[];
    instant timestamptz := statement_timestamp();
    session_uuid uuid := gen_random_uuid();
BEGIN
    IF session_user<>'pk_stewardship_web' AND NOT pg_has_role(session_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE') THEN
        RAISE EXCEPTION 'Only the web login signs in through Open form' USING ERRCODE='42501';
    END IF;
    -- A code, for a fresh live Django session of this sign-in, as
    -- stewardship_family_login_v1 requires; Open form never uses a link.
    IF code_digests IS NULL OR family_uuid IS NULL OR correlation IS NULL
       OR admin_session IS NULL
       OR NOT EXISTS (SELECT 1 FROM public.django_session
                      WHERE django_session.session_key=stewardship_family_assisted_login_v1.session_key
                        AND expire_date>instant)
       OR EXISTS (SELECT 1 FROM public.stewardship_portal_session
                  WHERE session_id=stewardship_family_assisted_login_v1.session_key)
       OR EXISTS (SELECT 1 FROM public.stewardship_family_session
                  WHERE session_id=stewardship_family_assisted_login_v1.session_key) THEN
        RETURN NULL;
    END IF;
    -- The Admin whose hand-off this is: a live portal session of a current
    -- Administrator, or a Staff member with the Family pledges designation
    -- (#3018, migration 0228): those who may open forms
    -- (accounts/assisted_entry.py may_open).
    SELECT * INTO admin_row FROM public.stewardship_portal_session
        WHERE id=admin_session FOR SHARE;
    IF admin_row.id IS NULL OR admin_row.revoked_at IS NOT NULL
       OR instant>=admin_row.expires_at
       OR instant>=admin_row.last_activity_at + interval '60 minutes'
       -- The role check stays, as earlier migrations' checks read it.
       OR NOT public.stewardship_export_authorized_v1(admin_row.principal_id)
       OR NOT public.stewardship_pledges_authorized_v1(admin_row.principal_id) THEN
        RETURN NULL;
    END IF;
    SELECT * INTO runtime_row FROM public.stewardship_system_configuration FOR SHARE;
    SELECT family_link_epoch INTO link_epoch FROM public.stewardship_credential_deployment FOR SHARE;
    SELECT * INTO campaign_row FROM public.stewardship_campaign WHERE id=runtime_row.current_campaign_id;
    SELECT * INTO config_row FROM public.stewardship_campaign_configuration
        WHERE id=campaign_row.active_configuration_id;
    SELECT * INTO credential_row FROM public.stewardship_campaign_credentials
        WHERE campaign_id=campaign_row.id FOR SHARE;
    testing := runtime_row.mode='testing';
    epoch := CASE WHEN testing THEN credential_row.rehearsal_epoch_id END;
    -- The same admission as accounts/family_authentication.py _scope with
    -- campaigns/lifecycle.py staff_entry_admitted, checked at this statement.
    -- In Testing (#205) it is the Family's own sign-in's admission: the
    -- current draft within its dates, with its rehearsal.
    IF runtime_row.id IS NULL OR runtime_row.restore_review_required OR link_epoch IS NULL
       OR campaign_row.id IS NULL OR config_row.id IS NULL OR credential_row.id IS NULL
       OR credential_row.go_live_gate OR credential_row.population_dirty
       OR public.stewardship_campaign_now_v1()<config_row.starts_at
       OR (testing AND (campaign_row.state<>'draft'
            OR public.stewardship_campaign_now_v1()>=config_row.ends_at
            OR NOT EXISTS (
                SELECT 1 FROM public.stewardship_rehearsal_epoch
                WHERE id=epoch AND campaign_id=campaign_row.id AND state='active')))
       OR (NOT testing AND campaign_row.state NOT IN ('scheduled','active','closed'))
       OR NOT EXISTS (SELECT 1 FROM public.stewardship_family_campaign
                      WHERE id=family_uuid AND campaign_id=campaign_row.id AND portal_eligible) THEN
        RETURN NULL;
    END IF;
    -- One MAC per accepted key, at most MAX_RING_KEYS (32,
    -- accounts/cryptography.py); the presented set must identify exactly
    -- this one eligible Family, as the Python lookup requires.
    IF jsonb_typeof(code_digests)<>'object'
       OR (SELECT count(*) FROM jsonb_object_keys(code_digests)) NOT BETWEEN 1 AND 32 THEN
        RETURN NULL;
    END IF;
    SELECT array_agg(DISTINCT mac.family_id) INTO matched
    FROM jsonb_each_text(code_digests) presented
    JOIN public.stewardship_family_code_mac mac
        ON mac.key_id=presented.key AND mac.digest=presented.value
        AND mac.campaign_id=campaign_row.id
    JOIN public.stewardship_family_campaign eligible
        ON eligible.id=mac.family_id AND eligible.portal_eligible;
    IF matched IS DISTINCT FROM ARRAY[family_uuid] THEN
        RETURN NULL;
    END IF;
    -- FAMILY_ABSOLUTE is 4 hours (accounts/session_policy.py).
    INSERT INTO public.stewardship_family_session(id, actor_id, correlation_id, version, mode,
        authenticated_at, last_activity_at, expires_at, family_id, session_id,
        rehearsal_epoch_id, credential_epoch, presence_section, assisted_by_id)
    VALUES (session_uuid, NULL, correlation, 1, runtime_row.mode, instant, instant,
        instant + interval '4 hours', family_uuid, session_key, epoch, link_epoch, '',
        admin_row.principal_id);
    RETURN session_uuid;
END $$;
ALTER FUNCTION public.stewardship_family_assisted_login_v1(character varying, uuid, uuid, jsonb, uuid) SECURITY DEFINER;

-- Refuse to commit unless the column, its check and the new function are
-- installed, each replaced body names the designation (the projection its
-- key), only Open form's sign-in is SECURITY DEFINER, and the replaced
-- functions' grants are unchanged. No temporary objects: the migration
-- login has no TEMP grant.
DO $check$
BEGIN
    IF NOT EXISTS(SELECT 1 FROM pg_attribute
        WHERE attrelid='public.stewardship_address_rule'::regclass
          AND attname='pledges' AND atttypid='boolean'::regtype
          AND attnotnull AND NOT attisdropped)
       OR NOT EXISTS(SELECT 1 FROM pg_attrdef d JOIN pg_attribute a
            ON a.attrelid=d.adrelid AND a.attnum=d.adnum
        WHERE d.adrelid='public.stewardship_address_rule'::regclass
          AND a.attname='pledges' AND pg_get_expr(d.adbin,d.adrelid)='false')
       OR NOT EXISTS(SELECT 1 FROM pg_constraint
        WHERE conrelid='public.stewardship_address_rule'::regclass
          AND conname='address_rule_pledges' AND contype='c'
          AND pg_get_constraintdef(oid)='CHECK (((NOT pledges) OR ((COALESCE(role, ''''::character varying))::text = ''staff''::text)))') THEN
        RAISE EXCEPTION 'Migration 0228: the pledges column or its check is missing';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_proc
        WHERE oid=to_regprocedure('public.stewardship_pledges_authorized_v1(uuid)')
          AND NOT prosecdef AND provolatile='s'
          AND position('a.pledges AND' IN prosrc)>0) THEN
        RAISE EXCEPTION 'Migration 0228: stewardship_pledges_authorized_v1 is missing';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_proc
        WHERE oid='public.stewardship_policy_projection_v1()'::regprocedure
          AND NOT prosecdef AND position('{"pledges": true}' IN prosrc)>0)
       OR NOT EXISTS(SELECT 1 FROM pg_proc
        WHERE oid='public.stewardship_export_request_authorized_v1(uuid,stewardship_export_request)'::regprocedure
          AND NOT prosecdef
          AND position('stewardship_pledges_authorized_v1(user_uuid)' IN prosrc)>0
          -- The timeline arm's recheck under the request's configuration,
          -- still ending in the role check 0144 reads.
          AND position('a.configuration_id=request.configuration_id' IN prosrc)>0
          AND position(E'AND stewardship_export_authorized_v1(user_uuid)\n        WHEN request.report=''campaign_archive''' IN prosrc)>0)
       OR NOT EXISTS(SELECT 1 FROM pg_proc
        WHERE oid='public.stewardship_financial_export_capture_v1()'::regprocedure
          AND NOT prosecdef
          AND position('stewardship_pledges_authorized_v1(NEW.actor_id)' IN prosrc)>0)
       OR NOT EXISTS(SELECT 1 FROM pg_proc
        WHERE oid='public.stewardship_directory_export_capture_v1()'::regprocedure
          AND NOT prosecdef
          AND position('stewardship_pledges_authorized_v1(NEW.actor_id)' IN prosrc)>0)
       OR NOT EXISTS(SELECT 1 FROM pg_proc
        WHERE oid='public.stewardship_pledge_review_guard_v1()'::regprocedure
          AND NOT prosecdef
          AND position('stewardship_pledges_authorized_v1(NEW.actor_id)' IN prosrc)>0)
       OR NOT EXISTS(SELECT 1 FROM pg_proc
        WHERE oid='public.stewardship_family_assisted_login_v1(character varying,uuid,uuid,jsonb,uuid)'::regprocedure
          AND prosecdef
          AND position('stewardship_pledges_authorized_v1(admin_row.principal_id)' IN prosrc)>0) THEN
        RAISE EXCEPTION 'Migration 0228: a replaced function lacks the designation';
    END IF;
    IF (SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default'), ';' ORDER BY p.proname)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN ('stewardship_policy_projection_v1',
            'stewardship_export_request_authorized_v1','stewardship_financial_export_capture_v1',
            'stewardship_directory_export_capture_v1','stewardship_pledge_review_guard_v1',
            'stewardship_family_assisted_login_v1'))
       IS DISTINCT FROM current_setting('stewardship.migration_0228_acl') THEN
        RAISE EXCEPTION 'Migration 0228: replaced function grants changed';
    END IF;
END
$check$;
