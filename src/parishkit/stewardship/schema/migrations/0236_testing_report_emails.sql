-- Frozen forward migration file 0236 (the repository-wide file sequence):
-- in Testing mode, report emails and Ministry leader emails count the
-- current rehearsal's Testing answers (#3151 slice 4; report-emails spec
-- "Testing figures"). This file is installed by its Django migration in the
-- campaigns app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and
-- checks that its copies of the cleanup functions equal the fresh-install
-- baseline's (schema/cleanup.sql and schema/production.sql). Reversing
-- needs its own forward migration.
--
-- Until now both counted live answers only, so a Testing email's figures
-- were zero. Nothing about a Production email changes: each replaced
-- function is its latest copy whole, and a Production send takes the
-- branches it took before. Nor does the routing of Testing mail.
--
-- It adds
--   stewardship_report_email_requests_v3   one rehearsal's open Additional
--       information requests, as v2 returns the live ones. A Testing
--       response makes no stored request, so it reads them from the
--       answers as the Additional information page does
--       (reports/information_testing.py): each Family's latest change of
--       the text, unless it cleared it. One that was stored anyway is read
--       at its stage. SECURITY DEFINER, for the worker and web logins only,
--       because the worker may not read answers.
--   stewardship_report_email_test_open_v1   refuses a report email test
--       while the campaign's go-live gate is closed (trigger
--       report_email_test_open): the cleanup's inventory is sealed by then,
--       so a test added later would make it, or Confirm Production, fail.
-- and replaces
--   stewardship_report_email_preparation_guard_v1 (0192)   a Testing send
--       records its own rehearsal's watermark, and its days begin at the
--       rehearsal's first answer when that is before the campaign's start;
--   stewardship_report_email_snapshot_guard_v1 (0196)   a Testing snapshot
--       lists its rehearsal's requests and pins no fact generation;
--   stewardship_leader_email_facts_v1 (0179)   in Testing, the counts are
--       of the active rehearsal's requests (0233's scoped selection);
--   stewardship_cleanup_relation_v1 and stewardship_cleanup_inventory_v1
--       (0232)   with the category report_email_tests.
-- A report email test made in Testing joins the go-live cleanup: its DELETE
-- moves from its guard to 0232's retention trigger. A Testing report's
-- snapshot, the only other record of these figures, is in the cleanup
-- already. The DO block at the end refuses to commit unless all of it is
-- installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' grants and settings before the replacement,
-- compared in the DO block. A transaction-local setting holds them, not a
-- temporary table: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0236_acl', (
    SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
        ORDER BY p.proname),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_cleanup_relation_v1',
        'stewardship_cleanup_inventory_v1',
        'stewardship_report_email_preparation_guard_v1',
        'stewardship_report_email_snapshot_guard_v1',
        'stewardship_leader_email_facts_v1')), true);

CREATE FUNCTION public.stewardship_report_email_requests_v3(campaign uuid, source uuid,
    as_of timestamptz, epoch uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path TO pg_catalog, public, pg_temp AS $$
BEGIN
    IF session_user NOT IN ('pk_stewardship_web','pk_stewardship_worker')
       AND NOT pg_has_role(session_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE') THEN
        RAISE EXCEPTION 'Only the web and worker logins read a Testing report''s requests'
            USING ERRCODE='42501';
    END IF;
    RETURN (WITH answers AS (
        SELECT s.id,s.family_id,s.family_version,s.submitted_at,
            coalesce(s.answers->>'additional_information','') AS text,
            lag(coalesce(s.answers->>'additional_information',''),1,'') OVER (
                PARTITION BY s.family_id ORDER BY s.family_version) AS previous
        FROM public.stewardship_submission s
        WHERE s.campaign_id=$1 AND s.mode='test' AND s.rehearsal_epoch_id=$4
    ), latest AS (
        -- Each Family's last change of the text; a blank one withdrew it.
        SELECT DISTINCT ON (a.family_id) a.* FROM answers a WHERE a.text<>a.previous
        ORDER BY a.family_id,a.family_version DESC
    ), items AS (
        SELECT coalesce(i.id,l.id) AS id,f.family_duid,l.submitted_at,l.text,
            CASE WHEN i.follow_up_needed THEN 'to_handle' ELSE 'to_review' END AS stage,
            coalesce(nullif(btrim(p.canonical::jsonb->>'lastName'),''),
                nullif(btrim(p.canonical::jsonb->>'mailingName'),''),
                nullif(btrim(concat_ws(' ',
                    nullif(btrim(p.canonical::jsonb->>'firstName'),''),
                    nullif(btrim(p.canonical::jsonb->>'lastName'),''))),''),
                CASE WHEN p.id IS NULL THEN 'Not in ParishSoft'
                    ELSE 'Name not recorded in ParishSoft' END) AS family_name
        FROM latest l
        JOIN public.stewardship_family_campaign f ON f.id=l.family_id
        LEFT JOIN public.stewardship_additional_information i ON i.submission_id=l.id
        LEFT JOIN public.stewardship_snapshot_family m ON m.snapshot_id=$2
            AND m.source_key=f.family_duid::text
        LEFT JOIN public.stewardship_source_family p ON p.id=m.payload_id
        WHERE l.text<>'' AND l.submitted_at<=$3
          AND (i.id IS NULL OR (i.disposition='current_actionable' AND i.followed_up_at IS NULL
            AND (i.follow_up_needed OR NOT coalesce((
                SELECT coalesce(r.review_decision,'ignored')='ignored'
                FROM public.stewardship_information_revision r WHERE r.item_id=i.id
                ORDER BY r.expected_version DESC LIMIT 1),false))))
    ) SELECT coalesce(jsonb_agg(jsonb_build_array(items.id,items.family_duid,items.family_name,
        items.submitted_at,items.text,items.stage) ORDER BY items.submitted_at,items.id),'[]'::jsonb)
        FROM items);
END $$;
REVOKE ALL ON FUNCTION public.stewardship_report_email_requests_v3(uuid,uuid,timestamptz,uuid) FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.stewardship_report_email_preparation_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE c public.stewardship_campaign_configuration%ROWTYPE;
        v public.stewardship_schedule_revision%ROWTYPE; expected jsonb;
        first_day date; last_day date;
BEGIN
    PERFORM pg_advisory_xact_lock(736220,1);
    IF TG_OP='DELETE' THEN
        RAISE EXCEPTION 'Report preparation history is retained' USING ERRCODE='23514';
    END IF;
    IF TG_OP='INSERT' THEN
        IF NEW.version<>1 OR NEW.cursor IS NOT NULL OR NEW.run_id IS NOT NULL
          OR NEW.task_fence IS NOT NULL OR NEW.worker_id IS NOT NULL
          OR NEW.covered_slots IS NOT NULL OR NEW.cutoff>public.stewardship_campaign_now_v1()
          OR NOT (
              (NEW.phase='dates' AND NEW.occurrence_id IS NULL)
              OR (NEW.phase='inputs' AND NEW.occurrence_id=NEW.id AND EXISTS(
                  SELECT 1 FROM public.stewardship_report_email_manual_request r
                  JOIN public.stewardship_schedule_occurrence o ON o.id=r.id
                  WHERE r.id=NEW.id AND r.task_id=NEW.task_id AND r.campaign_id=NEW.campaign_id
                    AND r.definition_id=NEW.definition_id AND r.revision_id=NEW.revision_id
                    AND o.definition_id=NEW.definition_id AND o.revision_id=NEW.revision_id
                    AND o.mode=NEW.mode AND o.target='admins' AND o.state='pending'
                    AND o.slot='manual:'||NEW.id::text)))
          OR EXISTS(SELECT 1 FROM public.stewardship_report_email_preparation p
              JOIN public.stewardship_task_run t ON t.root_id=p.task_id
              WHERE p.definition_id=NEW.definition_id AND p.mode=NEW.mode
                AND p.phase NOT IN ('complete','cancelled')
                AND t.state IN ('queued','running','retry_wait','abandoned'))
          OR NOT public.stewardship_report_email_scope_v1(NEW.campaign_id,NEW.revision_id,
              NEW.campaign_configuration_id,NEW.mode,NEW.rehearsal_epoch_id)
          OR NOT EXISTS(SELECT 1 FROM public.stewardship_schedule_definition d
              WHERE d.id=NEW.definition_id AND d.campaign_id=NEW.campaign_id
                AND d.current_revision_id=NEW.revision_id AND d.kind='report')
          OR NOT EXISTS(SELECT 1 FROM public.stewardship_task_run t WHERE t.id=NEW.task_id
              AND t.root_id=t.id AND t.task_type='report_email_prepare'
              AND t.domain_request_id=NEW.id AND t.idempotency_key=NEW.id::text
              AND t.state='queued' AND t.initiated_by_id IS NOT DISTINCT FROM NEW.actor_id)
        THEN RAISE EXCEPTION 'Report preparation lacks current schedule ownership' USING ERRCODE='23514'; END IF;
        RETURN NEW;
    END IF;
    IF ROW(NEW.id,NEW.created_at,NEW.campaign_id,NEW.definition_id,NEW.revision_id,
          NEW.campaign_configuration_id,NEW.task_id,NEW.mode,NEW.rehearsal_epoch_id)
        IS DISTINCT FROM
       ROW(OLD.id,OLD.created_at,OLD.campaign_id,OLD.definition_id,OLD.revision_id,
          OLD.campaign_configuration_id,OLD.task_id,OLD.mode,OLD.rehearsal_epoch_id)
      OR (NEW.cutoff<>OLD.cutoff AND NOT (OLD.version=1 AND OLD.phase='dates'
          AND NEW.phase='dates' AND NEW.cursor IS NULL AND NEW.occurrence_id IS NULL
          AND NEW.cutoff>=OLD.cutoff AND NEW.cutoff<=public.stewardship_campaign_now_v1()))
      OR NEW.version<>OLD.version+1 OR OLD.phase IN ('complete','cancelled')
      OR NEW.actor_id IS DISTINCT FROM NEW.worker_id
      OR NOT EXISTS(SELECT 1 FROM public.stewardship_task_run t WHERE t.id=NEW.run_id
          AND t.root_id=OLD.task_id AND t.task_type='report_email_prepare'
          AND t.domain_request_id=OLD.id
          AND public.stewardship_fact_live(t.id,NEW.task_fence,NEW.worker_id))
      OR (NEW.phase<>'cancelled' AND NOT public.stewardship_report_email_scope_v1(
          NEW.campaign_id,NEW.revision_id,NEW.campaign_configuration_id,NEW.mode,NEW.rehearsal_epoch_id))
      OR NOT (NEW.phase='cancelled' OR NEW.phase=OLD.phase
          OR (OLD.phase='dates' AND NEW.phase='cover')
          OR (OLD.phase='cover' AND NEW.phase IN ('inputs','complete'))
          OR (OLD.phase='inputs' AND NEW.phase='capture')
          OR (OLD.phase='capture' AND NEW.phase IN ('fanout','complete'))
          OR (OLD.phase='fanout' AND NEW.phase='complete'))
      OR (OLD.cursor IS NOT NULL AND (NEW.cursor IS NULL OR NEW.cursor<OLD.cursor))
      OR (OLD.phase<>'dates' AND NEW.cursor IS DISTINCT FROM OLD.cursor)
      OR NOT public.stewardship_report_email_page_v1(to_jsonb(OLD),to_jsonb(NEW))
      OR (OLD.occurrence_id IS NOT NULL AND NEW.occurrence_id IS DISTINCT FROM OLD.occurrence_id)
      OR (NEW.phase IN ('inputs','capture','fanout') AND NEW.occurrence_id IS NULL)
      OR (NEW.phase<>'cancelled' AND NEW.occurrence_id IS NOT NULL AND NOT EXISTS(
          SELECT 1 FROM public.stewardship_schedule_occurrence o
          WHERE o.id=NEW.occurrence_id AND o.definition_id=NEW.definition_id
            AND o.revision_id=NEW.revision_id AND o.mode=NEW.mode
            AND o.target='admins' AND o.due_at<=NEW.cutoff))
      -- The inputs are recorded exactly once, entering capture.
      OR (NOT (OLD.phase='inputs' AND NEW.phase='capture')
          AND ROW(NEW.covered_slots,NEW.as_of_kind,NEW.as_of,NEW.captured_at,NEW.report_day,
              NEW.source_id,NEW.submission_watermark,NEW.review_watermark,
              NEW.timezone_configuration_id,NEW.through_date)
            IS DISTINCT FROM
              ROW(OLD.covered_slots,OLD.as_of_kind,OLD.as_of,OLD.captured_at,OLD.report_day,
              OLD.source_id,OLD.submission_watermark,OLD.review_watermark,
              OLD.timezone_configuration_id,OLD.through_date))
    THEN RAISE EXCEPTION 'Report preparation requires a fenced monotonic transition' USING ERRCODE='23514'; END IF;
    IF OLD.phase='cover' AND NEW.phase IN ('inputs','complete') AND (EXISTS(
        SELECT 1 FROM public.stewardship_report_email_predecessors_v1(
            NEW.definition_id,NEW.mode,NEW.rehearsal_epoch_id)) OR EXISTS(
        SELECT 1 FROM public.stewardship_schedule_occurrence o
        WHERE o.revision_id=NEW.revision_id AND o.mode=NEW.mode AND o.target='admins'
          AND o.state='pending' AND o.task_id IS NULL AND o.outbox_id IS NULL
          AND o.due_at<=NEW.cutoff AND o.id IS DISTINCT FROM NEW.occurrence_id
          AND o.slot !~ '^manual:'
          AND NOT public.stewardship_schedule_slot_excluded_v1(o.definition_id,o.mode,o.target,o.slot)
          AND NOT EXISTS(SELECT 1 FROM public.stewardship_report_email_preparation other
              WHERE other.id<>NEW.id AND other.occurrence_id=o.id))) THEN
        RAISE EXCEPTION 'Report coverage must finish before its inputs' USING ERRCODE='23514';
    END IF;
    IF OLD.phase='inputs' AND NEW.phase='capture' THEN
        SELECT * INTO v FROM public.stewardship_schedule_revision WHERE id=NEW.revision_id;
        SELECT p.* INTO c FROM public.stewardship_campaign x
            JOIN public.stewardship_campaign_configuration p ON p.id=x.active_configuration_id
            WHERE x.id=NEW.campaign_id;
        -- The report day is held at the report end, not the end date: the
        -- day of the newest live response under the send's watermark when
        -- Staff entered one after the close (0192, #2298).
        expected:=public.stewardship_report_email_inputs_v1(v.values,NEW.covered_slots,
            NEW.captured_at,c.start_date,greatest(c.end_date,(SELECT max((s.submitted_at
                AT TIME ZONE public.stewardship_timezone_name_v1(c.timezone))::date)
              FROM public.stewardship_submission s WHERE s.campaign_id=NEW.campaign_id
                AND s.mode='live' AND s.campaign_sequence<=NEW.submission_watermark)),c.timezone);
        -- A Testing send counts its own rehearsal's answers instead (0236,
        -- #3151). Its days begin at the first of them when a draft took it
        -- before the campaign's start (#3143).
        IF NEW.mode='testing' THEN
            SELECT min(day),max(day) INTO first_day,last_day FROM (
                SELECT (s.submitted_at AT TIME ZONE public.stewardship_timezone_name_v1(c.timezone))::date AS day
                FROM public.stewardship_submission s WHERE s.campaign_id=NEW.campaign_id
                  AND s.mode='test' AND s.rehearsal_epoch_id=NEW.rehearsal_epoch_id
                  AND s.campaign_sequence<=NEW.submission_watermark) answered;
            expected:=public.stewardship_report_email_inputs_v1(v.values,NEW.covered_slots,
                NEW.captured_at,least(c.start_date,first_day),greatest(c.end_date,last_day),c.timezone);
        END IF;
        IF NEW.covered_slots IS DISTINCT FROM public.stewardship_report_email_slots_v1(NEW.occurrence_id,NEW.mode)
          OR NEW.as_of_kind IS DISTINCT FROM v.values->>'as_of'
          -- Captured in this transaction, on the campaign clock (#1786's
          -- conversion: the clock the capture reads, which a test may fix).
          OR NEW.captured_at NOT BETWEEN public.stewardship_campaign_now_v1()
              -(statement_timestamp()-transaction_timestamp()) AND public.stewardship_campaign_now_v1()
          OR NEW.timezone_configuration_id IS DISTINCT FROM c.id
          OR NEW.as_of IS DISTINCT FROM (expected->>'as_of')::timestamptz
          OR NEW.report_day IS DISTINCT FROM (expected->>'report_day')::date
          OR NEW.through_date IS DISTINCT FROM (expected->>'through_date')::date
          OR NOT EXISTS(SELECT 1 FROM public.stewardship_source_current current
              JOIN public.stewardship_source_snapshot s ON s.id=current.snapshot_id
              WHERE s.id=NEW.source_id AND s.state='promoted' AND s.compacted_at IS NULL)
          OR (NEW.mode<>'testing' AND NEW.submission_watermark<>coalesce((SELECT max(campaign_sequence)
              FROM public.stewardship_submission WHERE campaign_id=NEW.campaign_id AND mode='live'),0))
          OR (NEW.mode='testing' AND NEW.submission_watermark<>coalesce((SELECT max(campaign_sequence)
              FROM public.stewardship_submission WHERE campaign_id=NEW.campaign_id AND mode='test'
                AND rehearsal_epoch_id=NEW.rehearsal_epoch_id),0))
          -- The campaign's current pledge review watermark too (0185, #2202).
          OR NEW.review_watermark IS DISTINCT FROM
              public.stewardship_pledge_review_watermark_v1(NEW.campaign_id)
        THEN RAISE EXCEPTION 'Report inputs must be the exact current observation' USING ERRCODE='23514'; END IF;
    END IF;
    -- Fanout needs the snapshot, a recipient and something to send.
    IF NEW.phase='fanout' AND NOT EXISTS(SELECT 1 FROM public.stewardship_report_email_snapshot s
        WHERE s.preparation_id=NEW.id AND s.recipients<>'[]'::jsonb
          AND NOT public.stewardship_report_email_skipped_v1(s.id)) THEN
        RAISE EXCEPTION 'Report fanout requires its committed snapshot with something to send' USING ERRCODE='23514';
    END IF;
    -- A capture completes without fanout only when nothing is to be sent:
    -- the send is skipped as empty, or it has no recipient.
    IF OLD.phase='capture' AND NEW.phase='complete' AND NOT EXISTS(
        SELECT 1 FROM public.stewardship_report_email_snapshot s WHERE s.preparation_id=NEW.id
          AND (s.recipients='[]'::jsonb OR public.stewardship_report_email_skipped_v1(s.id))) THEN
        RAISE EXCEPTION 'Report capture completes only with nothing to send' USING ERRCODE='23514';
    END IF;
    IF OLD.phase='fanout' AND NEW.phase='complete' AND EXISTS(
        SELECT 1 FROM public.stewardship_report_email_snapshot s
        CROSS JOIN LATERAL jsonb_array_elements(s.recipients) member
        WHERE s.preparation_id=NEW.id AND NOT EXISTS(
            SELECT 1 FROM public.stewardship_report_email_recipient r
            WHERE r.snapshot_id=s.id AND r.address=member->>'address')) THEN
        RAISE EXCEPTION 'Report completion requires every cohort recipient' USING ERRCODE='23514';
    END IF;
    NEW.updated_at:=statement_timestamp();
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_report_email_snapshot_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE p public.stewardship_report_email_preparation%ROWTYPE;
        v public.stewardship_schedule_revision%ROWTYPE; requests jsonb; captured jsonb;
BEGIN
    PERFORM pg_advisory_xact_lock(736220,1);
    SELECT * INTO p FROM public.stewardship_report_email_preparation WHERE id=NEW.preparation_id;
    SELECT * INTO v FROM public.stewardship_schedule_revision WHERE id=p.revision_id;
    -- Each kept request carries its stage (to_review or to_handle) since
    -- 0196 (#2331), as requests_v2 returns it.
    SELECT jsonb_agg(jsonb_build_array(item->0,item->1,item->2,(item->>3)::timestamptz,item->4,
            item->5)
        ORDER BY position) INTO captured
        FROM jsonb_array_elements(NEW.blocks) b
        CROSS JOIN LATERAL jsonb_array_elements(coalesce(b->'data'->'items','[]'::jsonb))
            WITH ORDINALITY entry(item,position)
        WHERE b->>'block'='additional_information';
    -- The open requests are read only for a report with their block.
    IF EXISTS(SELECT 1 FROM jsonb_array_elements(v.values->'blocks') b
        WHERE b->>'block'='additional_information') THEN
        SELECT jsonb_agg(jsonb_build_array(item->0,item->1,item->2,(item->>3)::timestamptz,item->4,
                item->5)
            ORDER BY position) INTO requests
            -- A Testing send lists its rehearsal's requests (0236, #3151).
            FROM jsonb_array_elements(CASE p.mode
                WHEN 'testing' THEN public.stewardship_report_email_requests_v3(
                    p.campaign_id,p.source_id,p.as_of,p.rehearsal_epoch_id)
                ELSE public.stewardship_report_email_requests_v2(
                    p.campaign_id,p.source_id,p.as_of) END) WITH ORDINALITY entry(item,position);
    END IF;
    IF p.phase IS DISTINCT FROM 'capture' OR NEW.campaign_id<>p.campaign_id
      OR NEW.actor_id IS DISTINCT FROM NEW.worker_id
      OR NOT public.stewardship_report_email_live_v1(p.id,NEW.run_id,NEW.fence,NEW.worker_id)
      OR NOT EXISTS(SELECT 1 FROM public.stewardship_system_configuration
          WHERE active_configuration_id=NEW.configuration_id)
      OR NEW.values IS DISTINCT FROM v.values
      OR jsonb_typeof(NEW.blocks) IS DISTINCT FROM 'array'
      OR (SELECT jsonb_agg(jsonb_build_object('block',b->'block','version',b->'version')
              ORDER BY position) FROM jsonb_array_elements(NEW.blocks) WITH ORDINALITY x(b,position))
         IS DISTINCT FROM
         (SELECT jsonb_agg(jsonb_build_object('block',b->'block','version',b->'version')
              ORDER BY position) FROM jsonb_array_elements(v.values->'blocks') WITH ORDINALITY x(b,position))
      OR (EXISTS(SELECT 1 FROM jsonb_array_elements(NEW.blocks) b
              WHERE b->>'block'='additional_information' AND b->'data'<>'null'::jsonb)
          AND captured IS DISTINCT FROM requests)
      OR (EXISTS(SELECT 1 FROM jsonb_array_elements(NEW.blocks) b
              WHERE b->>'block'='additional_information' AND b->'data'='null'::jsonb)
          AND requests IS NOT NULL)
      OR NEW.has_content IS DISTINCT FROM EXISTS(SELECT 1 FROM jsonb_array_elements(NEW.blocks) b
          WHERE (b->>'block' NOT IN ('additional_information','compared_with_past_campaigns'))
             OR (b->>'block'='additional_information'
                 AND jsonb_array_length(coalesce(b->'data'->'items','[]'::jsonb))>0)
             OR (b->>'block'='compared_with_past_campaigns' AND b->'data'<>'null'::jsonb))
      OR NEW.recipients IS DISTINCT FROM public.stewardship_report_email_cohort_v1(v.values,NEW.configuration_id)
      -- A Testing send pins no generation: facts count live answers only,
      -- and its figures are kept only here (0236, #3151).
      OR ((p.through_date IS NULL OR p.mode='testing') AND NEW.fact_set_id IS NOT NULL)
      OR (p.through_date IS NOT NULL AND p.mode<>'testing' AND NOT EXISTS(SELECT 1 FROM public.stewardship_daily_fact_set f
          WHERE f.id=NEW.fact_set_id AND f.state='ready'
            AND ROW(f.campaign_id,f.population_scope,f.source_id,f.submission_watermark,
                f.review_watermark,f.timezone_configuration_id,f.through_date)=
              -- The pinned generation counts today's campaign Families
              -- (0196, #2331), as the report pages do by default.
              ROW(p.campaign_id,'current'::varchar,p.source_id,p.submission_watermark,
                coalesce(p.review_watermark,0),p.timezone_configuration_id,p.through_date)))
      OR length(NEW.subject)=0 OR NEW.subject ~ '[\r\n]' OR length(NEW.subject)>247
      OR octet_length(NEW.html) NOT BETWEEN 1 AND 8388608
      OR octet_length(NEW.text) NOT BETWEEN 1 AND 8388608
      OR jsonb_typeof(NEW.images) IS DISTINCT FROM 'array'
      OR EXISTS(SELECT 1 FROM jsonb_array_elements(NEW.images) image
          WHERE jsonb_typeof(image)<>'array' OR jsonb_array_length(image)<>2
            -- A content ID may hold '@', as the participation chart's does
            -- (participation@parishkit), which file 0156 refused (#1786).
            OR image->>0 !~ '^[A-Za-z0-9._@-]{1,64}$'
            OR substring(decode(image->>1,'base64') FROM 1 FOR 8)<>decode('89504e470d0a1a0a','hex')
            OR octet_length(decode(image->>1,'base64'))>1048576)
    THEN RAISE EXCEPTION 'Report snapshot lacks its exact capture' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_leader_email_facts_v1(addresses jsonb)
    RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    runtime public.stewardship_system_configuration%ROWTYPE;
    leaders jsonb;
    scope bigint[];
    selection jsonb;
    rehearsal uuid;
BEGIN
    SELECT * INTO runtime FROM public.stewardship_system_configuration;
    WITH led AS MATERIALIZED (
        SELECT DISTINCT leader.email, leader.ministry_duid::bigint AS duid
        FROM public.stewardship_ministry_leaders_v1() leader
    ), users AS MATERIALIZED (
        SELECT rule.email FROM public.stewardship_address_rule rule
        WHERE rule.configuration_id=runtime.active_configuration_id
          AND rule.role='ministry_leader'
          AND (addresses IS NULL OR addresses OPERATOR(pg_catalog.?) rule.email)
    )
    SELECT coalesce(jsonb_agg(jsonb_build_object('email', users.email, 'duids',
            coalesce((SELECT jsonb_agg(led.duid ORDER BY led.duid) FROM led
                      WHERE led.email=users.email), '[]'::jsonb))
        ORDER BY users.email), '[]'::jsonb)
      INTO leaders FROM users;
    SELECT array_agg(DISTINCT duid.value::bigint) INTO scope
    FROM jsonb_array_elements(leaders) item
    CROSS JOIN LATERAL jsonb_array_elements_text(item->'duids') duid(value);
    -- The requests that count now (0236, #3151): in Testing, the campaign's
    -- active rehearsal's; otherwise the live ones.
    IF runtime.mode='testing' THEN
        SELECT e.id INTO rehearsal FROM public.stewardship_rehearsal_epoch e
            WHERE e.campaign_id=runtime.current_campaign_id AND e.state='active';
    END IF;
    IF rehearsal IS NOT NULL AND scope IS NOT NULL THEN
        selection := public.stewardship_ministry_followup_v3(
            runtime.current_campaign_id,
            '{"search": "", "ministry": "", "action": "any", "state": "unresolved", "outcome": "any", "history": "current", "sort": "newest", "assignee": "any", "presence": "current"}'::jsonb,
            false, scope, NULL, 'test', rehearsal, NULL, NULL, 0);
    ELSIF runtime.current_campaign_id IS NOT NULL AND scope IS NOT NULL THEN
        selection := public.stewardship_ministry_followup_v1(
            runtime.current_campaign_id,
            '{"search": "", "ministry": "", "action": "any", "state": "unresolved", "outcome": "any", "history": "current", "sort": "newest", "assignee": "any", "presence": "current"}'::jsonb,
            false, scope, NULL, NULL, NULL, 0);
    END IF;
    RETURN (
        SELECT coalesce(jsonb_agg(jsonb_build_object('email', item->>'email',
            'ministries', coalesce((
                SELECT jsonb_agg(jsonb_build_object(
                    'duid', (listed.value->>'duid')::integer,
                    'name', listed.value->>'name',
                    'join', (SELECT count(*) FROM jsonb_array_elements(selection->'rows') hit
                             WHERE hit->'ministry_duid'=listed.value->'duid'
                               AND hit->>'action'='join'),
                    'leave', (SELECT count(*) FROM jsonb_array_elements(selection->'rows') hit
                              WHERE hit->'ministry_duid'=listed.value->'duid'
                                AND hit->>'action'='leave'))
                    ORDER BY listed.position)
                FROM jsonb_array_elements(coalesce(selection->'ministries', '[]'::jsonb))
                    WITH ORDINALITY listed(value, position)
                WHERE item->'duids' OPERATOR(pg_catalog.@>) jsonb_build_array(listed.value->'duid')), '[]'::jsonb))
            ORDER BY item->>'email'), '[]'::jsonb)
        FROM jsonb_array_elements(leaders) item);
END $$;
ALTER FUNCTION public.stewardship_leader_email_facts_v1(addresses jsonb) SECURITY DEFINER;

-- The cleanup categories: today's, in their order, then the new one.
ALTER TABLE public.stewardship_production_target DROP CONSTRAINT production_target_category;
ALTER TABLE public.stewardship_production_target ADD CONSTRAINT production_target_category CHECK (category::text = ANY (ARRAY[
        ('baselines'::varchar)::text,('session_data'::varchar)::text,('family_sessions'::varchar)::text,
        ('ministry_requests'::varchar)::text,('occurrences'::varchar)::text,('occurrence_events'::varchar)::text,
        ('outbox_events'::varchar)::text,('outbox_messages'::varchar)::text,('outbox_renders'::varchar)::text,
        ('proposals'::varchar)::text,('rehearsal_credentials'::varchar)::text,('rehearsal_macs'::varchar)::text,
        ('schedule_fulfillments'::varchar)::text,('source_pins'::varchar)::text,('submission_receipts'::varchar)::text,
        ('submissions'::varchar)::text,('prior_inventory_targets'::varchar)::text,('daily_digest_recipients'::varchar)::text,
        ('daily_digest_ready'::varchar)::text,('daily_digest_snapshots'::varchar)::text,('daily_digest_fact_pins'::varchar)::text,
        ('recovery_replacements'::varchar)::text,('weekly_digest_recipients'::varchar)::text,('weekly_digest_snapshots'::varchar)::text,
        ('engagement'::varchar)::text,('report_email_recipients'::varchar)::text,('report_email_snapshots'::varchar)::text,
        ('report_email_fact_pins'::varchar)::text,('proposal_reviews'::varchar)::text,('proposal_resolutions'::varchar)::text,
        ('added_member_links'::varchar)::text,('refresh_checks'::varchar)::text,('census_additions'::varchar)::text,
        ('census_addition_resolutions'::varchar)::text,('ministry_revisions'::varchar)::text,('ministry_roster_entries'::varchar)::text,
        ('pledge_reviews'::varchar)::text,('pledge_refresh_checks'::varchar)::text,('pledge_open_checks'::varchar)::text,
        ('limitation_reviews'::varchar)::text,('information_items'::varchar)::text,('information_revisions'::varchar)::text,
        ('publication_plans'::varchar)::text,('publication_entities'::varchar)::text,('publication_fields'::varchar)::text,
        ('review_runs'::varchar)::text,('report_email_tests'::varchar)::text
    ]));

CREATE OR REPLACE FUNCTION public.stewardship_cleanup_relation_v1(target_category text)
RETURNS text LANGUAGE sql IMMUTABLE SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT CASE target_category
        WHEN 'baselines' THEN 'stewardship_family_form_baseline'
        WHEN 'family_sessions' THEN 'stewardship_family_session'
        WHEN 'ministry_requests' THEN 'stewardship_ministry_request'
        WHEN 'occurrences' THEN 'stewardship_schedule_occurrence'
        WHEN 'occurrence_events' THEN 'stewardship_occurrence_transition'
        WHEN 'outbox_events' THEN 'stewardship_outbox_event'
        WHEN 'outbox_messages' THEN 'stewardship_outbox_message'
        WHEN 'outbox_renders' THEN 'stewardship_outbox_render'
        WHEN 'proposals' THEN 'stewardship_proposed_change'
        WHEN 'schedule_fulfillments' THEN 'stewardship_schedule_fulfillment'
        WHEN 'source_pins' THEN 'stewardship_source_pin'
        WHEN 'submission_receipts' THEN 'stewardship_submission_receipt'
        WHEN 'submissions' THEN 'stewardship_submission'
        WHEN 'prior_inventory_targets' THEN 'stewardship_production_target'
        WHEN 'daily_digest_recipients' THEN 'stewardship_daily_digest_recipient'
        WHEN 'daily_digest_ready' THEN 'stewardship_daily_digest_ready'
        WHEN 'daily_digest_snapshots' THEN 'stewardship_daily_digest_snapshot'
        WHEN 'daily_digest_fact_pins' THEN 'stewardship_fact_pin'
        WHEN 'recovery_replacements' THEN 'stewardship_recovery_replacement'
        WHEN 'weekly_digest_recipients' THEN 'stewardship_weekly_digest_recipient'
        WHEN 'weekly_digest_snapshots' THEN 'stewardship_weekly_digest_snapshot'
        WHEN 'engagement' THEN 'stewardship_family_engagement'
        WHEN 'report_email_recipients' THEN 'stewardship_report_email_recipient'
        WHEN 'report_email_snapshots' THEN 'stewardship_report_email_snapshot'
        WHEN 'report_email_fact_pins' THEN 'stewardship_fact_pin'
        WHEN 'proposal_reviews' THEN 'stewardship_proposal_review'
        WHEN 'proposal_resolutions' THEN 'stewardship_proposal_resolution'
        WHEN 'added_member_links' THEN 'stewardship_added_member_link'
        WHEN 'refresh_checks' THEN 'stewardship_refresh_check'
        WHEN 'census_additions' THEN 'stewardship_census_addition'
        WHEN 'census_addition_resolutions' THEN 'stewardship_census_addition_resolution'
        WHEN 'ministry_revisions' THEN 'stewardship_ministry_revision'
        WHEN 'ministry_roster_entries' THEN 'stewardship_ministry_roster_entry'
        WHEN 'pledge_reviews' THEN 'stewardship_pledge_review'
        WHEN 'pledge_refresh_checks' THEN 'stewardship_pledge_refresh_check'
        WHEN 'pledge_open_checks' THEN 'stewardship_pledge_open_check'
        WHEN 'limitation_reviews' THEN 'stewardship_limitation_review'
        WHEN 'information_items' THEN 'stewardship_additional_information'
        WHEN 'information_revisions' THEN 'stewardship_information_revision'
        WHEN 'publication_plans' THEN 'stewardship_publication_plan'
        WHEN 'publication_entities' THEN 'stewardship_publication_entity'
        WHEN 'publication_fields' THEN 'stewardship_publication_field'
        WHEN 'review_runs' THEN 'stewardship_review_run'
        WHEN 'report_email_tests' THEN 'stewardship_report_email_test'
        ELSE NULL END
$$;

CREATE OR REPLACE FUNCTION public.stewardship_cleanup_inventory_v1(campaign_uuid uuid)
RETURNS TABLE(category text, target_id uuid)
LANGUAGE sql STABLE AS $$
    WITH epochs AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_rehearsal_epoch WHERE campaign_id=campaign_uuid
    ), responses AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_submission
        WHERE campaign_id=campaign_uuid AND mode='test'
          AND rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), baselines AS NOT MATERIALIZED (
        SELECT b.id FROM public.stewardship_family_form_baseline b
        JOIN public.stewardship_family_campaign f ON f.id=b.family_id
        WHERE f.campaign_id=campaign_uuid AND b.mode='test'
          AND b.rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), sessions AS NOT MATERIALIZED (
        SELECT s.id,s.session_id FROM public.stewardship_family_session s
        JOIN public.stewardship_family_campaign f ON f.id=s.family_id
        WHERE f.campaign_id=campaign_uuid AND s.mode='testing'
          AND s.rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), messages AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_outbox_message
        WHERE campaign_id=campaign_uuid AND mode='testing' AND routing='testing_override'
    ), occurrences AS NOT MATERIALIZED (
        SELECT o.id FROM public.stewardship_schedule_occurrence o
        JOIN public.stewardship_schedule_definition d ON d.id=o.definition_id
        WHERE d.campaign_id=campaign_uuid AND o.mode='testing' AND o.routing='testing_override'
    ), digest_snapshots AS NOT MATERIALIZED (
        SELECT s.id FROM public.stewardship_daily_digest_snapshot s
        JOIN public.stewardship_daily_digest_preparation p ON p.id=s.preparation_id
        WHERE s.campaign_id=campaign_uuid AND p.mode='testing'
          AND p.rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), digest_ready AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_daily_digest_ready
        WHERE snapshot_id IN (SELECT id FROM digest_snapshots)
    ), weekly_snapshots AS NOT MATERIALIZED (
        SELECT s.id FROM public.stewardship_weekly_digest_snapshot s
        JOIN public.stewardship_weekly_digest_preparation p ON p.id=s.preparation_id
        WHERE s.campaign_id=campaign_uuid AND p.mode='testing'
          AND p.rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), report_preparations AS NOT MATERIALIZED (
        -- Report emails (#1786): the rehearsal's sends. Their preparations
        -- are retained history, as the digests' are.
        SELECT id FROM public.stewardship_report_email_preparation
        WHERE campaign_id=campaign_uuid AND mode='testing'
          AND rehearsal_epoch_id IN (SELECT id FROM epochs)
    ), report_snapshots AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_report_email_snapshot
        WHERE preparation_id IN (SELECT id FROM report_preparations)
    ), proposals AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_proposed_change
        WHERE submission_id IN (SELECT id FROM responses)
    ), ministry AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_ministry_request
        WHERE submission_id IN (SELECT id FROM responses)
    ), pledges AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_pledge_review
        WHERE submission_id IN (SELECT id FROM responses)
    ), items AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_additional_information
        WHERE submission_id IN (SELECT id FROM responses)
    ), additions AS NOT MATERIALIZED (
        -- A parish-added census change (#3151) names its Family, not an
        -- answer: a Testing one while the Family has no live submission,
        -- since its guard admits a live one only beside a live submission.
        SELECT a.id FROM public.stewardship_census_addition a
        JOIN public.stewardship_family_campaign f ON f.id=a.family_id
        WHERE f.campaign_id=campaign_uuid AND NOT EXISTS (
            SELECT 1 FROM public.stewardship_submission s
            WHERE s.family_id=a.family_id AND s.mode='live')
    ), plans AS NOT MATERIALIZED (
        -- A ParishSoft update plan made in Testing mode, never confirmed.
        SELECT id FROM public.stewardship_publication_plan
        WHERE campaign_id=campaign_uuid AND testing
    ), entities AS NOT MATERIALIZED (
        SELECT id FROM public.stewardship_publication_entity
        WHERE plan_id IN (SELECT id FROM plans)
    )
    SELECT 'baselines',id FROM baselines
    UNION ALL SELECT 'family_sessions',id FROM sessions
    UNION ALL SELECT 'session_data',id FROM sessions WHERE session_id IS NOT NULL
    UNION ALL SELECT 'submissions',id FROM responses
    UNION ALL SELECT 'proposals',id FROM proposals
    UNION ALL SELECT 'ministry_requests',id FROM ministry
    UNION ALL SELECT 'submission_receipts',id FROM public.stewardship_submission_receipt
        WHERE submission_id IN (SELECT id FROM responses)
    UNION ALL SELECT 'source_pins',id FROM public.stewardship_source_pin
        WHERE (parent_kind='submission' AND parent_id IN (SELECT id FROM responses))
           OR (parent_kind='form_baseline' AND parent_id IN (SELECT id FROM baselines))
           OR (parent_kind='digest' AND parent_id IN (SELECT id FROM digest_snapshots))
           OR (parent_kind='digest' AND parent_id IN (SELECT id FROM report_preparations))
    UNION ALL SELECT 'daily_digest_snapshots',id FROM digest_snapshots
    UNION ALL SELECT 'daily_digest_ready',id FROM digest_ready
    UNION ALL SELECT 'daily_digest_recipients',id FROM public.stewardship_daily_digest_recipient
        WHERE ready_id IN (SELECT id FROM digest_ready)
    UNION ALL SELECT 'daily_digest_fact_pins',id FROM public.stewardship_fact_pin
        WHERE parent_kind='digest' AND parent_id IN (SELECT id FROM digest_snapshots)
    UNION ALL SELECT 'weekly_digest_snapshots',id FROM weekly_snapshots
    UNION ALL SELECT 'weekly_digest_recipients',id FROM public.stewardship_weekly_digest_recipient
        WHERE snapshot_id IN (SELECT id FROM weekly_snapshots)
    UNION ALL SELECT 'report_email_snapshots',id FROM report_snapshots
    UNION ALL SELECT 'report_email_recipients',id FROM public.stewardship_report_email_recipient
        WHERE snapshot_id IN (SELECT id FROM report_snapshots)
    UNION ALL SELECT 'report_email_fact_pins',id FROM public.stewardship_fact_pin
        WHERE parent_kind='digest' AND parent_id IN (SELECT id FROM report_preparations)
    UNION ALL SELECT 'occurrences',id FROM occurrences
    UNION ALL SELECT 'recovery_replacements',id FROM public.stewardship_recovery_replacement
        WHERE previous_id IN (SELECT id FROM occurrences)
          AND replacement_id IN (SELECT id FROM occurrences)
    UNION ALL SELECT 'occurrence_events',id FROM public.stewardship_occurrence_transition
        WHERE occurrence_id IN (SELECT id FROM occurrences)
    UNION ALL SELECT 'schedule_fulfillments',f.id FROM public.stewardship_schedule_fulfillment f
        JOIN public.stewardship_schedule_definition d ON d.id=f.definition_id
        WHERE d.campaign_id=campaign_uuid AND f.mode='testing'
          AND f.occurrence_id IN (SELECT id FROM occurrences)
    UNION ALL SELECT 'outbox_messages',id FROM messages
    UNION ALL SELECT 'outbox_renders',id FROM public.stewardship_outbox_render
        WHERE message_id IN (SELECT id FROM messages)
    UNION ALL SELECT 'outbox_events',id FROM public.stewardship_outbox_event
        WHERE message_id IN (SELECT id FROM messages)
    UNION ALL SELECT 'prior_inventory_targets',i.id FROM public.stewardship_production_target i
        JOIN public.stewardship_production_request r ON r.id=i.request_id
        WHERE r.campaign_id=campaign_uuid AND r.state='cancelled'
    -- Testing Family engagement (#477; the table arrives in campaigns 0002,
    -- after this file, which function-body deferral allows at installation).
    UNION ALL SELECT 'engagement',e.id FROM public.stewardship_family_engagement e
        JOIN public.stewardship_family_campaign f ON f.id=e.family_id
        WHERE f.campaign_id=campaign_uuid AND e.mode='test'
          AND e.rehearsal_epoch_id IN (SELECT id FROM epochs)
    -- What a review, follow-up or ParishSoft update could make from a
    -- Testing answer (#3151; these tables arrive after this file too).
    UNION ALL SELECT 'proposal_reviews',id FROM public.stewardship_proposal_review
        WHERE proposal_id IN (SELECT id FROM proposals)
    UNION ALL SELECT 'proposal_resolutions',id FROM public.stewardship_proposal_resolution
        WHERE proposal_id IN (SELECT id FROM proposals)
    UNION ALL SELECT 'added_member_links',id FROM public.stewardship_added_member_link
        WHERE proposal_id IN (SELECT id FROM proposals)
    UNION ALL SELECT 'refresh_checks',id FROM public.stewardship_refresh_check
        WHERE proposal_id IN (SELECT id FROM proposals)
           OR request_id IN (SELECT id FROM ministry)
    UNION ALL SELECT 'census_additions',id FROM additions
    UNION ALL SELECT 'census_addition_resolutions',id FROM public.stewardship_census_addition_resolution
        WHERE addition_id IN (SELECT id FROM additions)
    UNION ALL SELECT 'ministry_revisions',id FROM public.stewardship_ministry_revision
        WHERE request_id IN (SELECT id FROM ministry)
    UNION ALL SELECT 'ministry_roster_entries',id FROM public.stewardship_ministry_roster_entry
        WHERE request_id IN (SELECT id FROM ministry)
    UNION ALL SELECT 'pledge_reviews',id FROM pledges
    UNION ALL SELECT 'pledge_refresh_checks',id FROM public.stewardship_pledge_refresh_check
        WHERE review_id IN (SELECT id FROM pledges)
    UNION ALL SELECT 'pledge_open_checks',id FROM public.stewardship_pledge_open_check
        WHERE submission_id IN (SELECT id FROM responses)
    UNION ALL SELECT 'limitation_reviews',id FROM public.stewardship_limitation_review
        WHERE submission_id IN (SELECT id FROM responses)
    UNION ALL SELECT 'information_items',id FROM items
    UNION ALL SELECT 'information_revisions',id FROM public.stewardship_information_revision
        WHERE item_id IN (SELECT id FROM items)
    UNION ALL SELECT 'publication_plans',id FROM plans
    UNION ALL SELECT 'publication_entities',id FROM entities
    UNION ALL SELECT 'publication_fields',id FROM public.stewardship_publication_field
        WHERE entity_id IN (SELECT id FROM entities)
    -- A review wizard run: only a Testing draft is cleaned up, and a draft
    -- has no live answer to start one on.
    UNION ALL SELECT 'review_runs',id FROM public.stewardship_review_run
        WHERE campaign_id=campaign_uuid
    -- A report email test made in Testing: the email it kept counted the
    -- rehearsal's answers (#3151 slice 4).
    UNION ALL SELECT 'report_email_tests',id FROM public.stewardship_report_email_test
        WHERE campaign_id=campaign_uuid AND mode='testing'
$$;

-- A report email test stays until go-live's cleanup deletes a Testing one:
-- its guard keeps INSERT and UPDATE, and its DELETE moves to the retention
-- trigger 0232 gave the review records, with the refusal it has always had.
DROP TRIGGER IF EXISTS report_email_test_guard ON public.stewardship_report_email_test;
CREATE TRIGGER report_email_test_guard BEFORE INSERT OR UPDATE
    ON public.stewardship_report_email_test
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_report_email_test_guard_v1();
-- A test is refused from Start go-live until Confirm Production or Stop, as
-- Send now is (stewardship_report_email_scope_v1). Its name puts this after
-- the guard, which has checked the work lock Start go-live takes too.
CREATE FUNCTION public.stewardship_report_email_test_open_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF EXISTS(SELECT 1 FROM public.stewardship_campaign_credentials k
        WHERE k.campaign_id=NEW.campaign_id AND k.go_live_gate) THEN
        RAISE EXCEPTION 'Report email tests are refused during go-live' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.stewardship_report_email_test_open_v1() FROM PUBLIC;
CREATE TRIGGER report_email_test_open BEFORE INSERT ON public.stewardship_report_email_test
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_report_email_test_open_v1();
DROP TRIGGER IF EXISTS report_email_test_retention ON public.stewardship_report_email_test;
CREATE TRIGGER report_email_test_retention BEFORE DELETE ON public.stewardship_report_email_test
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_review_record_retention_v1('report_email_tests','Report email tests are retained');
DROP TRIGGER IF EXISTS production_cleanup_protect ON public.stewardship_report_email_test;
CREATE TRIGGER production_cleanup_protect BEFORE DELETE ON public.stewardship_report_email_test
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_cleanup_protect_v1('report_email_tests');

-- Refuse to commit unless everything above is installed as declared.
DO $check$
DECLARE preparation text; snapshot text; facts text;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_report_email_requests_v3(uuid,uuid,timestamptz,uuid)')
          AND p.prosecdef AND p.proacl IS NOT NULL
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND strpos(p.prosrc,'s.mode=''test'' AND s.rehearsal_epoch_id=$4')>0) THEN
        RAISE EXCEPTION 'Migration 0236: the Testing requests read is not installed as declared';
    END IF;
    SELECT p.prosrc INTO preparation FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_report_email_preparation_guard_v1()');
    SELECT p.prosrc INTO snapshot FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_report_email_snapshot_guard_v1()');
    SELECT p.prosrc INTO facts FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_leader_email_facts_v1(jsonb)') AND p.prosecdef;
    IF preparation IS NULL
       OR strpos(preparation,'AND s.mode=''test'' AND s.rehearsal_epoch_id=NEW.rehearsal_epoch_id')=0
       OR strpos(preparation,'least(c.start_date,first_day),greatest(c.end_date,last_day)')=0
       OR strpos(preparation,'NEW.mode=''testing'' AND NEW.submission_watermark<>')=0
       OR strpos(preparation,'NEW.mode<>''testing'' AND NEW.submission_watermark<>')=0
       OR strpos(preparation,'stewardship_pledge_review_watermark_v1(NEW.campaign_id)')=0 THEN
        RAISE EXCEPTION 'Migration 0236: the report preparation guard is not installed as declared';
    END IF;
    IF snapshot IS NULL
       OR strpos(snapshot,'stewardship_report_email_requests_v3(')=0
       OR strpos(snapshot,'stewardship_report_email_requests_v2(')=0
       OR strpos(snapshot,'OR p.mode=''testing'') AND NEW.fact_set_id IS NOT NULL')=0
       OR strpos(snapshot,'p.through_date IS NOT NULL AND p.mode<>''testing'' AND NOT EXISTS')=0 THEN
        RAISE EXCEPTION 'Migration 0236: the report snapshot guard is not installed as declared';
    END IF;
    IF facts IS NULL OR strpos(facts,'stewardship_ministry_followup_v3(')=0
       OR strpos(facts,'stewardship_ministry_followup_v1(')=0
       OR strpos(facts,'e.state=''active''')=0 THEN
        RAISE EXCEPTION 'Migration 0236: the Ministry leader email counts are not installed as declared';
    END IF;
    IF public.stewardship_cleanup_relation_v1('report_email_tests') IS DISTINCT FROM 'stewardship_report_email_test'
       OR public.stewardship_cleanup_relation_v1('review_runs') IS DISTINCT FROM 'stewardship_review_run'
       OR strpos(pg_get_functiondef('public.stewardship_cleanup_inventory_v1(uuid)'::regprocedure),
            '''report_email_tests''')=0
       OR strpos(pg_get_functiondef('public.stewardship_cleanup_inventory_v1(uuid)'::regprocedure),
            '''review_runs''')=0
       OR strpos(pg_get_constraintdef((SELECT oid FROM pg_constraint
              WHERE conname='production_target_category'
                AND conrelid='public.stewardship_production_target'::regclass)),'''report_email_tests''')=0 THEN
        RAISE EXCEPTION 'Migration 0236: the report email test cleanup category is not installed as declared';
    END IF;
    -- tgtype 7: row, before, insert; 23: row, before, insert and update;
    -- 11: row, before, delete.
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
            WHERE t.tgrelid='public.stewardship_report_email_test'::regclass
              AND t.tgname='report_email_test_open' AND t.tgtype=7 AND t.tgenabled='O'
              AND p.oid=to_regprocedure('public.stewardship_report_email_test_open_v1()')
              AND strpos(p.prosrc,'k.campaign_id=NEW.campaign_id AND k.go_live_gate')>0) THEN
        RAISE EXCEPTION 'Migration 0236: report email tests are not refused during go-live';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t WHERE t.tgrelid='public.stewardship_report_email_test'::regclass
            AND t.tgname='report_email_test_guard' AND t.tgtype=23 AND t.tgenabled='O')
       OR (SELECT count(*) FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
            WHERE t.tgrelid='public.stewardship_report_email_test'::regclass
              AND t.tgtype=11 AND t.tgenabled='O'
              AND ((t.tgname='report_email_test_retention'
                    AND p.proname='stewardship_review_record_retention_v1'
                    AND t.tgargs=convert_to('report_email_tests','UTF8')||'\x00'::bytea
                        ||convert_to('Report email tests are retained','UTF8')||'\x00'::bytea)
                OR (t.tgname='production_cleanup_protect'
                    AND p.proname='stewardship_cleanup_protect_v1'
                    AND t.tgargs=convert_to('report_email_tests','UTF8')||'\x00'::bytea)))<>2 THEN
        RAISE EXCEPTION 'Migration 0236: a report email test trigger is not installed as declared';
    END IF;
    IF current_setting('stewardship.migration_0236_acl', true) IS DISTINCT FROM (
    SELECT count(*)||':'||coalesce(string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce((SELECT array_agg(c ORDER BY c) FROM unnest(p.proconfig) c)::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text,';'
        ORDER BY p.proname),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_cleanup_relation_v1',
        'stewardship_cleanup_inventory_v1',
        'stewardship_report_email_preparation_guard_v1',
        'stewardship_report_email_snapshot_guard_v1',
        'stewardship_leader_email_facts_v1')) THEN
        RAISE EXCEPTION 'Migration 0236: a replaced function''s owner, grants or settings changed';
    END IF;
END
$check$;
