-- The request table's export_format_known check intentionally retains the
-- PostgreSQL-deparsed ANY/ARRAY form required by model/schema comparison.
-- Replacing it with equivalent IN syntax changes the fresh-baseline contract.
-- Frozen migration 0037 adds family_test_names_snapshot_id, its table and the
-- family_test_names arm of export_report_known (#817); the request and
-- publication guards below already name them, and 0037 installs their copies.
-- Frozen migration 0071 likewise adds comparison_snapshot_id, its table and
-- the campaign_comparison arm (#1018); the two guards below name it too, and
-- 0071 installs their copies.
CREATE TABLE stewardship_export_request (
    id uuid NOT NULL PRIMARY KEY,
    created_at timestamptz DEFAULT statement_timestamp() NOT NULL,
    actor_id uuid NULL, correlation_id uuid NOT NULL, campaign_id uuid NOT NULL,
    requester_id uuid NOT NULL, request_key uuid NOT NULL, task_id uuid NOT NULL UNIQUE,
    fact_set_id uuid NULL, configuration_id uuid NOT NULL, report varchar(32) NOT NULL,
    format varchar(4) NOT NULL, browser_timezone varchar(254) NOT NULL,
    parameters jsonb NOT NULL, authorization_scope jsonb NOT NULL,
    information_snapshot_id uuid NULL, directory_snapshot_id uuid NULL, ministry_snapshot_id uuid NULL,
    financial_snapshot_id uuid NULL,
    CONSTRAINT export_request_replay UNIQUE(requester_id,request_key),
    CONSTRAINT export_report_known CHECK (
        (directory_snapshot_id IS NULL AND fact_set_id IS NOT NULL AND financial_snapshot_id IS NULL AND information_snapshot_id IS NULL AND ministry_snapshot_id IS NULL AND report::text='participation'::text)
        OR (directory_snapshot_id IS NULL AND fact_set_id IS NULL AND financial_snapshot_id IS NULL
            AND format::text=ANY(ARRAY[('csv'::varchar)::text,('xlsx'::varchar)::text,('pdf'::varchar)::text])
            AND information_snapshot_id IS NOT NULL AND ministry_snapshot_id IS NULL AND report::text='additional_information'::text)
        OR (directory_snapshot_id IS NOT NULL AND fact_set_id IS NULL AND financial_snapshot_id IS NULL
            AND format::text=ANY(ARRAY[('csv'::varchar)::text,('xlsx'::varchar)::text,('pdf'::varchar)::text])
            AND information_snapshot_id IS NULL AND ministry_snapshot_id IS NULL AND report::text=ANY(ARRAY[('family_directory'::varchar)::text,('postal_outreach'::varchar)::text]))
        OR (directory_snapshot_id IS NULL AND fact_set_id IS NULL AND financial_snapshot_id IS NULL
            AND format::text=ANY(ARRAY[('csv'::varchar)::text,('xlsx'::varchar)::text,('pdf'::varchar)::text])
            AND information_snapshot_id IS NULL AND ministry_snapshot_id IS NOT NULL AND report::text='ministry'::text)
        OR (directory_snapshot_id IS NULL AND fact_set_id IS NULL AND financial_snapshot_id IS NOT NULL
            AND format::text=ANY(ARRAY[('csv'::varchar)::text,('xlsx'::varchar)::text,('pdf'::varchar)::text])
            AND information_snapshot_id IS NULL AND ministry_snapshot_id IS NULL AND report::text='financial'::text)),
    CONSTRAINT export_format_known CHECK ((format)::text = ANY ((ARRAY['csv'::character varying, 'png'::character varying, 'pdf'::character varying, 'xlsx'::character varying])::text[]))
);
CREATE TABLE "stewardship_export_attempt" ("id" uuid NOT NULL PRIMARY KEY, "created_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL, "actor_id" uuid NULL, "correlation_id" uuid NOT NULL, "request_id" uuid NOT NULL, "run_id" uuid NOT NULL, "fence" bigint NOT NULL CHECK ("fence" >= 0), "claim_event_id" uuid NOT NULL, CONSTRAINT "export_attempt_claim" UNIQUE ("request_id", "run_id", "fence"), CONSTRAINT "export_attempt_positive_fence" CHECK ("fence" > 0));
CREATE TABLE "stewardship_export_publication" ("id" uuid NOT NULL PRIMARY KEY, "created_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL, "actor_id" uuid NULL, "correlation_id" uuid NOT NULL, "request_id" uuid NOT NULL UNIQUE, "attempt_id" uuid NOT NULL UNIQUE, "size" bigint NOT NULL CHECK ("size" >= 0), "sha256" varchar(64) NOT NULL, "row_count" integer NOT NULL CHECK ("row_count" >= 0), "expires_at" timestamp with time zone NOT NULL, CONSTRAINT "export_publication_size" CHECK (("size" > 0 AND "size" <= 536870912)), CONSTRAINT "export_publication_digest" CHECK ("sha256"::text ~ '^[0-9a-f]{64}$'), CONSTRAINT "export_publication_expiry" CHECK ("expires_at" > ("created_at")));
CREATE TABLE "stewardship_export_cancellation" ("id" uuid NOT NULL PRIMARY KEY, "created_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL, "actor_id" uuid NULL, "correlation_id" uuid NOT NULL, "request_id" uuid NOT NULL UNIQUE);
CREATE TABLE "stewardship_export_download_grant" ("id" uuid NOT NULL PRIMARY KEY, "created_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL, "actor_id" uuid NULL, "correlation_id" uuid NOT NULL, "publication_id" uuid NOT NULL, "requester_id" uuid NOT NULL, "expires_at" timestamp with time zone NOT NULL, CONSTRAINT "export_download_expiry" CHECK ("expires_at" > ("created_at")));
CREATE TABLE "stewardship_export_download_use" ("id" uuid NOT NULL PRIMARY KEY, "created_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL, "actor_id" uuid NULL, "correlation_id" uuid NOT NULL, "grant_id" uuid NOT NULL UNIQUE);
ALTER TABLE "stewardship_export_request" ADD CONSTRAINT "stewardship_export_r_campaign_id_f253c145_fk_stewardsh" FOREIGN KEY ("campaign_id") REFERENCES "stewardship_campaign" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "stewardship_export_request" ADD CONSTRAINT "stewardship_export_r_task_id_bd2b1408_fk_stewardsh" FOREIGN KEY ("task_id") REFERENCES "stewardship_task_run" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "stewardship_export_request" ADD CONSTRAINT "stewardship_export_r_fact_set_id_5d0c1ba5_fk_stewardsh" FOREIGN KEY ("fact_set_id") REFERENCES "stewardship_daily_fact_set" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "stewardship_export_request" ADD CONSTRAINT "stewardship_export_r_configuration_id_f6866b66_fk_stewardsh" FOREIGN KEY ("configuration_id") REFERENCES "stewardship_configuration_version" ("id") DEFERRABLE INITIALLY DEFERRED;
CREATE INDEX "stewardship_export_request_correlation_id_2a35f42f" ON "stewardship_export_request" ("correlation_id");
CREATE INDEX "stewardship_export_request_campaign_id_f253c145" ON "stewardship_export_request" ("campaign_id");
CREATE INDEX "stewardship_export_request_fact_set_id_5d0c1ba5" ON "stewardship_export_request" ("fact_set_id");
CREATE INDEX "stewardship_export_request_configuration_id_f6866b66" ON "stewardship_export_request" ("configuration_id");
CREATE INDEX "export_requester_history" ON "stewardship_export_request" ("requester_id", "created_at");
ALTER TABLE "stewardship_export_attempt" ADD CONSTRAINT "stewardship_export_a_request_id_21bce85e_fk_stewardsh" FOREIGN KEY ("request_id") REFERENCES "stewardship_export_request" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "stewardship_export_attempt" ADD CONSTRAINT "stewardship_export_a_run_id_4efd4d0b_fk_stewardsh" FOREIGN KEY ("run_id") REFERENCES "stewardship_task_run" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "stewardship_export_attempt" ADD CONSTRAINT "stewardship_export_a_claim_event_id_c943d1e7_fk_stewardsh" FOREIGN KEY ("claim_event_id") REFERENCES "stewardship_task_event" ("id") DEFERRABLE INITIALLY DEFERRED;
CREATE INDEX "stewardship_export_attempt_correlation_id_ec07da14" ON "stewardship_export_attempt" ("correlation_id");
CREATE INDEX "stewardship_export_attempt_request_id_21bce85e" ON "stewardship_export_attempt" ("request_id");
CREATE INDEX "stewardship_export_attempt_run_id_4efd4d0b" ON "stewardship_export_attempt" ("run_id");
CREATE INDEX "stewardship_export_attempt_claim_event_id_c943d1e7" ON "stewardship_export_attempt" ("claim_event_id");
ALTER TABLE "stewardship_export_publication" ADD CONSTRAINT "stewardship_export_p_request_id_892aa861_fk_stewardsh" FOREIGN KEY ("request_id") REFERENCES "stewardship_export_request" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "stewardship_export_publication" ADD CONSTRAINT "stewardship_export_p_attempt_id_1982e248_fk_stewardsh" FOREIGN KEY ("attempt_id") REFERENCES "stewardship_export_attempt" ("id") DEFERRABLE INITIALLY DEFERRED;
CREATE INDEX "stewardship_export_publication_correlation_id_334c6a33" ON "stewardship_export_publication" ("correlation_id");
CREATE INDEX "export_expiry" ON "stewardship_export_publication" ("expires_at");
ALTER TABLE "stewardship_export_cancellation" ADD CONSTRAINT "stewardship_export_c_request_id_23f2e1a4_fk_stewardsh" FOREIGN KEY ("request_id") REFERENCES "stewardship_export_request" ("id") DEFERRABLE INITIALLY DEFERRED;
CREATE INDEX "stewardship_export_cancellation_correlation_id_abd66c87" ON "stewardship_export_cancellation" ("correlation_id");
CREATE INDEX "stewardship_export_download_grant_correlation_id_a6d860d3" ON "stewardship_export_download_grant" ("correlation_id");
ALTER TABLE "stewardship_export_download_use" ADD CONSTRAINT "stewardship_export_d_grant_id_523b50eb_fk_stewardsh" FOREIGN KEY ("grant_id") REFERENCES "stewardship_export_download_grant" ("id") DEFERRABLE INITIALLY DEFERRED;
CREATE INDEX "stewardship_export_download_use_correlation_id_cd1a7a1c" ON "stewardship_export_download_use" ("correlation_id");

-- Current projection policy is an additional SQL boundary, not a substitute for
-- the caller's verified Google session and coherent YAML policy checks.
CREATE FUNCTION public.stewardship_export_authorized_v1(user_uuid uuid, admin_only boolean DEFAULT false)
RETURNS boolean LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    SELECT coalesce((SELECT CASE WHEN admin_only THEN roles ? 'administrator'
        ELSE roles ?| ARRAY['administrator','staff'] END FROM (
        SELECT coalesce(a.roles,'[]'::jsonb) AS roles
        FROM stewardship_portal_user u CROSS JOIN stewardship_system_configuration r
        LEFT JOIN stewardship_address_rule a ON a.configuration_id=r.active_configuration_id
            AND a.email=lower(u.email)
        WHERE u.id=user_uuid AND NOT u.disabled
    ) candidate),false)
$$;

CREATE FUNCTION public.stewardship_export_admitted_v1(campaign_uuid uuid, mutating boolean)
RETURNS boolean LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    SELECT EXISTS(SELECT 1 FROM stewardship_campaign c
        CROSS JOIN stewardship_system_configuration r
        WHERE c.id=campaign_uuid AND r.active_configuration_id IS NOT NULL
          AND NOT r.restore_review_required
          AND c.state IN ('draft','scheduled','active','closed','archived')
          AND (NOT mutating OR (
            NOT EXISTS(SELECT 1 FROM stewardship_campaign_work_gate g
                WHERE g.campaign_id=c.id AND g.state<>'released')
            AND EXISTS(SELECT 1 FROM stewardship_campaign_credentials k
                WHERE k.campaign_id=c.id AND NOT k.go_live_gate))))
$$;

-- Export admission is ordered per campaign (736232), not behind every holder
-- of the global work-order lock (736220,1) such as a source promotion (#147).
-- Admission (transition=false) takes only its campaign's exclusive lock, and
-- skips it inside a transaction that already holds the global lock, since
-- that lock already excludes every transition. A transition that changes
-- what stewardship_export_admitted_v1 reads for a campaign (transition=true)
-- joins the global order first and then takes the same campaign lock, always
-- in that order: it waits for every export already admitted there to commit,
-- and a later admission waits for it and then sees its effect. Admission
-- must take this lock before any row lock a transition may hold.
CREATE FUNCTION public.stewardship_export_campaign_lock_v1(campaign_uuid uuid, transition boolean)
RETURNS void LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF campaign_uuid IS NULL OR transition IS NULL THEN
        RAISE EXCEPTION 'Export ordering requires a campaign' USING ERRCODE='23514';
    END IF;
    IF transition THEN
        PERFORM pg_advisory_xact_lock(736220,1);
    ELSIF EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
        AND classid=736220 AND objid=1 AND objsubid=2 AND mode='ExclusiveLock' AND granted) THEN
        RETURN;
    END IF;
    PERFORM pg_advisory_xact_lock(736232,hashtext(campaign_uuid::text));
END $$;

CREATE FUNCTION public.stewardship_export_immutable_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    -- The one admitted change (#1398, migration 0109): once an ended
    -- export's saved data is discarded, its discard, run as the schema
    -- owner, clears the request's or the latest-data resolution's link to
    -- the fact generation it used, so fact compaction may remove it.
    IF TG_OP='UPDATE'
       AND TG_TABLE_NAME IN ('stewardship_export_request','stewardship_exact_export_resolution')
       AND to_jsonb(OLD)->>'fact_set_id' IS NOT NULL
       AND to_jsonb(NEW)->'fact_set_id'='null'::jsonb
       AND to_jsonb(NEW)-'fact_set_id'=to_jsonb(OLD)-'fact_set_id'
       AND pg_has_role(current_user,(SELECT relowner FROM pg_class WHERE oid=TG_RELID),'USAGE')
       AND EXISTS(SELECT 1 FROM stewardship_export_discard d
           WHERE (TG_TABLE_NAME='stewardship_export_request'
                  AND d.request_id=(to_jsonb(OLD)->>'id')::uuid)
              OR (TG_TABLE_NAME='stewardship_exact_export_resolution'
                  AND d.exact_request_id=(to_jsonb(OLD)->>'request_id')::uuid)) THEN
        RETURN NEW;
    END IF;
    -- A Testing export's records go with their request at go-live
    -- (stewardship_testing_export_purge_v1, 0237).
    IF TG_OP='DELETE' AND stewardship_export_record_purged_v1(TG_TABLE_NAME,to_jsonb(OLD)) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'Export history is immutable' USING ERRCODE = '23514';
END $$;

CREATE FUNCTION public.stewardship_export_request_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE facts stewardship_daily_fact_set%ROWTYPE;
        snapshot stewardship_information_export_snapshot%ROWTYPE;
        directory stewardship_directory_export_snapshot%ROWTYPE;
        ministry stewardship_ministry_export_snapshot%ROWTYPE;
        financial stewardship_financial_export_snapshot%ROWTYPE;
        names stewardship_family_test_names_export_snapshot%ROWTYPE;
        timeline stewardship_timeline_export_snapshot%ROWTYPE;
        comparison stewardship_comparison_export_snapshot%ROWTYPE;
        handoff boolean; inputs_valid boolean:=false;
BEGIN
    PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,false);
    SELECT EXISTS(SELECT 1 FROM stewardship_exact_export_resolution x
        JOIN stewardship_exact_export_request r ON r.id=x.request_id
        WHERE x.export_id=NEW.id AND x.fact_set_id=NEW.fact_set_id
          AND ROW(NEW.campaign_id,NEW.requester_id,NEW.request_key,NEW.configuration_id,NEW.format,NEW.browser_timezone)=
              ROW(r.campaign_id,r.requester_id,NEW.id,r.configuration_id,r.format,r.browser_timezone)
          AND stewardship_fact_live(x.run_id,x.fence,x.worker_id)) INTO handoff;
    IF NEW.report='participation' AND NEW.parameters OPERATOR(pg_catalog.?) 'mode' THEN
        -- A Testing rehearsal's figures are calculated for the export and
        -- kept in its own capture (0237, #3151): no fact generation.
        inputs_valid:=NEW.fact_set_id IS NULL
            AND NEW.parameters->>'population_scope' IN ('historical','current')
            AND NEW.parameters=jsonb_build_object(
                'population_scope',NEW.parameters->>'population_scope',
                'sort','date_asc','selected_ids','[]'::jsonb,'filters','{}'::jsonb,
                'mode','testing','epoch',NEW.parameters->>'epoch')
            AND stewardship_export_rehearsal_open_v1(NEW.campaign_id,NEW.parameters);
    ELSIF NEW.report='participation' THEN
        SELECT * INTO facts FROM stewardship_daily_fact_set WHERE id=NEW.fact_set_id FOR SHARE;
        inputs_valid:=facts.id IS NOT NULL AND facts.state='ready'
            AND facts.campaign_id=NEW.campaign_id
            AND NEW.parameters=jsonb_build_object('population_scope',facts.population_scope,
                'sort','date_asc','selected_ids','[]'::jsonb,'filters','{}'::jsonb);
    ELSIF NEW.report='ministry' THEN
        SELECT * INTO ministry FROM stewardship_ministry_export_snapshot WHERE id=NEW.ministry_snapshot_id;
        inputs_valid:=ministry.id IS NOT NULL AND ministry.campaign_id=NEW.campaign_id
            AND NEW.parameters=ministry.parameters AND NEW.authorization_scope=ministry.authorization_scope
            AND (ministry.actor_id=NEW.requester_id
                OR stewardship_export_authorized_v1(NEW.requester_id,true)
                OR EXISTS(SELECT 1 FROM stewardship_export_request prior
                    WHERE prior.ministry_snapshot_id=ministry.id AND prior.requester_id=NEW.requester_id));
    ELSIF NEW.report='additional_information' THEN
        SELECT * INTO snapshot FROM stewardship_information_export_snapshot WHERE id=NEW.information_snapshot_id;
        inputs_valid:=snapshot.id IS NOT NULL AND snapshot.campaign_id=NEW.campaign_id
            AND NEW.parameters=snapshot.parameters
            AND (snapshot.actor_id=NEW.requester_id
                OR stewardship_export_authorized_v1(NEW.requester_id,true)
                OR EXISTS(SELECT 1 FROM stewardship_export_request prior
                    WHERE prior.information_snapshot_id=snapshot.id
                      AND prior.requester_id=NEW.requester_id));
    ELSIF NEW.report IN ('family_directory','postal_outreach') THEN
        SELECT * INTO directory FROM stewardship_directory_export_snapshot WHERE id=NEW.directory_snapshot_id;
        inputs_valid:=directory.id IS NOT NULL AND directory.campaign_id=NEW.campaign_id
            AND NEW.parameters=directory.parameters
            AND (NEW.report='postal_outreach')=(directory.parameters->>'postal')::boolean
            AND (directory.actor_id=NEW.requester_id
                OR stewardship_export_authorized_v1(NEW.requester_id,true)
                OR EXISTS(SELECT 1 FROM stewardship_export_request prior
                    WHERE prior.directory_snapshot_id=directory.id
                      AND prior.requester_id=NEW.requester_id));
    ELSIF NEW.report='financial' THEN
        SELECT * INTO financial FROM stewardship_financial_export_snapshot WHERE id=NEW.financial_snapshot_id;
        inputs_valid:=financial.id IS NOT NULL AND financial.campaign_id=NEW.campaign_id
            AND NEW.parameters=financial.parameters
            AND (financial.actor_id=NEW.requester_id
                OR stewardship_export_authorized_v1(NEW.requester_id,true)
                OR EXISTS(SELECT 1 FROM stewardship_export_request prior
                    WHERE prior.financial_snapshot_id=financial.id
                      AND prior.requester_id=NEW.requester_id));
    ELSIF NEW.report='family_test_names' THEN
        SELECT * INTO names FROM stewardship_family_test_names_export_snapshot
            WHERE id=NEW.family_test_names_snapshot_id;
        inputs_valid:=names.id IS NOT NULL AND names.campaign_id=NEW.campaign_id
            AND NEW.parameters=names.parameters
            AND (names.actor_id=NEW.requester_id
                OR stewardship_export_authorized_v1(NEW.requester_id,true)
                OR EXISTS(SELECT 1 FROM stewardship_export_request prior
                    WHERE prior.family_test_names_snapshot_id=names.id
                      AND prior.requester_id=NEW.requester_id));
    ELSIF NEW.report='family_timeline' THEN
        -- One Family's timeline (migration 0063): its own capture, for the
        -- requester who captured it or an Administrator, who may also
        -- regenerate another's. Staff may request it since #1799; the
        -- request authorization checks the requester's role.
        SELECT * INTO timeline FROM stewardship_timeline_export_snapshot WHERE id=NEW.timeline_snapshot_id;
        inputs_valid:=timeline.id IS NOT NULL AND timeline.campaign_id=NEW.campaign_id
            AND NEW.parameters=timeline.parameters
            AND (timeline.actor_id=NEW.requester_id
                OR stewardship_export_authorized_v1(NEW.requester_id,true));
    ELSIF NEW.report='campaign_comparison' THEN
        -- The Campaign comparison (migration 0071): its own capture, for
        -- the requester who captured it, an Administrator, or a requester
        -- of an earlier export of it, as the financial capture.
        SELECT * INTO comparison FROM stewardship_comparison_export_snapshot
            WHERE id=NEW.comparison_snapshot_id;
        inputs_valid:=comparison.id IS NOT NULL AND comparison.campaign_id=NEW.campaign_id
            AND NEW.parameters=comparison.parameters
            AND (comparison.actor_id=NEW.requester_id
                OR stewardship_export_authorized_v1(NEW.requester_id,true)
                OR EXISTS(SELECT 1 FROM stewardship_export_request prior
                    WHERE prior.comparison_snapshot_id=comparison.id
                      AND prior.requester_id=NEW.requester_id));
    ELSIF NEW.report='campaign_archive' THEN
        -- The campaign archive workbook (migration 0084): an Administrator's
        -- XLSX of one ready historical fact set, cut off at a day that set
        -- holds, final or partial, named for its stewardship year. The
        -- worker reads the submissions itself under those pins.
        SELECT * INTO facts FROM stewardship_daily_fact_set WHERE id=NEW.fact_set_id FOR SHARE;
        inputs_valid:=facts.id IS NOT NULL AND facts.state='ready'
            AND facts.population_scope='historical' AND facts.campaign_id=NEW.campaign_id
            AND NEW.format='xlsx' AND jsonb_typeof(NEW.parameters)='object'
            AND (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(NEW.parameters) k)
                =ARRAY['cutoff_date','final','year']
            AND jsonb_typeof(NEW.parameters->'final')='boolean'
            AND jsonb_typeof(NEW.parameters->'year')='number'
            AND NEW.parameters->>'year' ~ '^2[01][0-9]{2}$'
            AND jsonb_typeof(NEW.parameters->'cutoff_date')='string'
            AND NEW.parameters->>'cutoff_date' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
            AND EXISTS(SELECT 1 FROM stewardship_daily_fact d WHERE d.fact_set_id=facts.id
                AND d.local_date::text=NEW.parameters->>'cutoff_date')
            -- Only a closed or archived campaign's archive may be final.
            AND (NEW.parameters->'final'='false'::jsonb OR EXISTS(SELECT 1
                FROM stewardship_campaign c WHERE c.id=NEW.campaign_id
                  AND c.state IN ('closed','archived')))
            AND stewardship_export_authorized_v1(NEW.requester_id,true);
    END IF;
    IF inputs_valid IS DISTINCT FROM true OR NEW.actor_id IS DISTINCT FROM NEW.requester_id
       OR NOT stewardship_export_request_authorized_v1(NEW.requester_id,NEW)
       OR NOT stewardship_export_admitted_v1(NEW.campaign_id,true)
       OR (NOT handoff AND NOT EXISTS(SELECT 1 FROM stewardship_system_configuration
           WHERE active_configuration_id=NEW.configuration_id))
       OR (current_user='pk_stewardship_worker' AND NOT handoff)
       OR (NEW.report<>'ministry' AND NEW.authorization_scope<>'{"capability":"campaign_report"}'::jsonb)
       -- A capture an ended export's discard cleared is never used again
       -- (#1398, migration 0109): its file could not be made.
       OR '{}'::jsonb IN (snapshot.document,directory.document,ministry.document,
           financial.document,names.document,timeline.document,comparison.document)
       OR NOT EXISTS(SELECT 1 FROM pg_timezone_names
           WHERE name=public.stewardship_timezone_name_v1(NEW.browser_timezone))
       OR NOT EXISTS(SELECT 1 FROM stewardship_task_run t WHERE t.id=NEW.task_id
           AND t.root_id=t.id AND t.task_type='report_export' AND t.domain_request_id=NEW.id
           AND t.initiated_by_id=NEW.requester_id AND t.idempotency_key=NEW.id::text
           AND t.state='queued')
    THEN RAISE EXCEPTION 'Export request lacks exact authorized input/task binding'
        USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION public.stewardship_export_pin_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    -- A Testing rehearsal's export uses no fact generation to pin (0237).
    IF NEW.report IN ('participation','campaign_archive')
       AND stewardship_export_rehearsal_v1(NEW.parameters) IS NULL AND NOT EXISTS(SELECT 1 FROM stewardship_fact_pin WHERE fact_set_id=NEW.fact_set_id
        AND parent_kind='export' AND parent_id=NEW.id)
    THEN RAISE EXCEPTION 'Export requires its retained fact pin' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION public.stewardship_export_attempt_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE request stewardship_export_request%ROWTYPE;
BEGIN
    PERFORM pg_advisory_xact_lock(736220,1);
    SELECT * INTO request FROM stewardship_export_request WHERE id=NEW.request_id;
    IF request.id IS NULL OR NOT stewardship_export_admitted_v1(request.campaign_id,true)
       OR NOT stewardship_export_request_authorized_v1(request.requester_id,request)
       OR EXISTS(SELECT 1 FROM stewardship_export_publication WHERE request_id=request.id)
       OR EXISTS(SELECT 1 FROM stewardship_export_cancellation WHERE request_id=request.id)
       OR NOT EXISTS(SELECT 1 FROM stewardship_task_run t JOIN stewardship_task_event e ON e.id=NEW.claim_event_id
           WHERE t.id=NEW.run_id AND t.root_id=request.task_id AND t.task_type='report_export'
             AND t.domain_request_id=request.id
             AND t.state='running' AND t.fence=NEW.fence AND t.worker_id=NEW.actor_id
             AND t.lease_expires_at>clock_timestamp() AND e.run_id=t.id
             AND e.action='claim' AND e.fence=t.fence AND e.worker_id=t.worker_id)
    THEN RAISE EXCEPTION 'Export attempt lacks live authorized ownership' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION public.stewardship_export_publication_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE request stewardship_export_request%ROWTYPE;
BEGIN
    PERFORM pg_advisory_xact_lock(736220,1);
    SELECT * INTO request FROM stewardship_export_request WHERE id=NEW.request_id;
    IF request.id IS NULL OR NOT stewardship_export_admitted_v1(request.campaign_id,true)
       OR NOT stewardship_export_request_authorized_v1(request.requester_id,request)
       OR EXISTS(SELECT 1 FROM stewardship_export_cancellation WHERE request_id=request.id)
       OR NEW.expires_at > NEW.created_at + interval '7 days 1 minute'
       OR NOT (
           (request.report='participation' AND EXISTS(SELECT 1 FROM stewardship_daily_fact_set f
               WHERE f.id=request.fact_set_id AND f.state='ready' AND f.expected_count=NEW.row_count))
           -- A Testing rehearsal's days are in the export's own capture (0237).
           OR (request.report='participation'
               AND stewardship_export_rehearsal_v1(request.parameters) IS NOT NULL AND EXISTS(
               SELECT 1 FROM stewardship_participation_export_snapshot s
               WHERE s.request_id=request.id
                 AND jsonb_array_length(s.document->'days')=NEW.row_count))
           OR (request.report='additional_information' AND EXISTS(
               SELECT 1 FROM stewardship_information_export_snapshot s
               WHERE s.id=request.information_snapshot_id AND s.row_count=NEW.row_count))
           OR (request.report IN ('family_directory','postal_outreach') AND EXISTS(
               SELECT 1 FROM stewardship_directory_export_snapshot s
               WHERE s.id=request.directory_snapshot_id AND s.row_count=NEW.row_count))
           OR (request.report='ministry' AND EXISTS(
               SELECT 1 FROM stewardship_ministry_export_snapshot s
               WHERE s.id=request.ministry_snapshot_id AND s.row_count=NEW.row_count))
           OR (request.report='financial' AND EXISTS(
               SELECT 1 FROM stewardship_financial_export_snapshot s
               WHERE s.id=request.financial_snapshot_id AND s.row_count=NEW.row_count))
           OR (request.report='family_test_names' AND EXISTS(
               SELECT 1 FROM stewardship_family_test_names_export_snapshot s
               WHERE s.id=request.family_test_names_snapshot_id AND s.row_count=NEW.row_count))
           OR (request.report='family_timeline' AND EXISTS(
               SELECT 1 FROM stewardship_timeline_export_snapshot s
               WHERE s.id=request.timeline_snapshot_id AND s.row_count=NEW.row_count))
           OR (request.report='campaign_comparison' AND EXISTS(
               SELECT 1 FROM stewardship_comparison_export_snapshot s
               WHERE s.id=request.comparison_snapshot_id AND s.row_count=NEW.row_count))
           OR (request.report='campaign_archive' AND NEW.row_count>0 AND EXISTS(
               SELECT 1 FROM stewardship_daily_fact_set f
               WHERE f.id=request.fact_set_id AND f.state='ready')))
       OR NOT EXISTS(SELECT 1 FROM stewardship_export_attempt a JOIN stewardship_task_run t ON t.id=a.run_id
           WHERE a.id=NEW.attempt_id AND a.request_id=request.id AND a.actor_id=NEW.actor_id
             AND t.state='running' AND t.fence=a.fence AND t.worker_id=a.actor_id
             AND t.lease_expires_at>clock_timestamp())
    THEN RAISE EXCEPTION 'Export publication lacks live authorized ownership' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION public.stewardship_export_cancellation_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE request stewardship_export_request%ROWTYPE;
BEGIN
    PERFORM pg_advisory_xact_lock(736220,1);
    SELECT * INTO request FROM stewardship_export_request WHERE id=NEW.request_id;
    IF request.id IS NULL OR NOT stewardship_export_admitted_v1(request.campaign_id,true)
       OR NOT stewardship_export_request_authorized_v1(NEW.actor_id,request)
       OR (NEW.actor_id<>request.requester_id AND NOT stewardship_export_authorized_v1(NEW.actor_id,true))
       OR EXISTS(SELECT 1 FROM stewardship_export_publication WHERE request_id=request.id)
    THEN RAISE EXCEPTION 'Export cancellation is not admitted' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION public.stewardship_export_download_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE grant_row stewardship_export_download_grant%ROWTYPE;
        receipt stewardship_export_publication%ROWTYPE;
        request stewardship_export_request%ROWTYPE;
BEGIN
    IF TG_TABLE_NAME='stewardship_export_download_grant' THEN
        grant_row:=NEW;
        IF NEW.actor_id IS DISTINCT FROM NEW.requester_id
           OR NEW.expires_at>NEW.created_at + interval '2 minutes'
        THEN RAISE EXCEPTION 'Download grant has invalid ownership or lifetime' USING ERRCODE='23514'; END IF;
    ELSE
        SELECT * INTO grant_row FROM stewardship_export_download_grant WHERE id=NEW.grant_id;
        IF grant_row.id IS NULL OR NEW.actor_id IS DISTINCT FROM grant_row.requester_id
           OR grant_row.expires_at<=clock_timestamp()
        THEN RAISE EXCEPTION 'Download grant is unavailable' USING ERRCODE='23514'; END IF;
    END IF;
    SELECT * INTO receipt FROM stewardship_export_publication WHERE id=grant_row.publication_id;
    SELECT * INTO request FROM stewardship_export_request WHERE id=receipt.request_id;
    IF receipt.id IS NULL OR receipt.expires_at<=clock_timestamp()
       OR NOT stewardship_export_admitted_v1(request.campaign_id,false)
       OR NOT stewardship_export_request_authorized_v1(grant_row.requester_id,request)
       OR (grant_row.requester_id<>request.requester_id
           AND NOT stewardship_export_authorized_v1(grant_row.requester_id,true))
    THEN RAISE EXCEPTION 'Download is not authorized' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;

DO $$ DECLARE name text;
BEGIN
    FOREACH name IN ARRAY ARRAY['request','attempt','publication','cancellation','download_grant','download_use'] LOOP
        EXECUTE format('CREATE TRIGGER export_immutable BEFORE UPDATE OR DELETE ON %I '
            'FOR EACH ROW EXECUTE FUNCTION stewardship_export_immutable_v1()', 'stewardship_export_' || name);
    END LOOP;
END $$;
CREATE TRIGGER export_request_insert BEFORE INSERT ON stewardship_export_request
FOR EACH ROW EXECUTE FUNCTION stewardship_export_request_guard_v1();
CREATE CONSTRAINT TRIGGER export_pin_complete AFTER INSERT ON stewardship_export_request
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION stewardship_export_pin_guard_v1();
CREATE TRIGGER export_attempt_insert BEFORE INSERT ON stewardship_export_attempt
FOR EACH ROW EXECUTE FUNCTION stewardship_export_attempt_guard_v1();
CREATE TRIGGER export_publication_insert BEFORE INSERT ON stewardship_export_publication
FOR EACH ROW EXECUTE FUNCTION stewardship_export_publication_guard_v1();
CREATE TRIGGER export_cancellation_insert BEFORE INSERT ON stewardship_export_cancellation
FOR EACH ROW EXECUTE FUNCTION stewardship_export_cancellation_guard_v1();
CREATE TRIGGER export_download_grant_insert BEFORE INSERT ON stewardship_export_download_grant
FOR EACH ROW EXECUTE FUNCTION stewardship_export_download_guard_v1();
CREATE TRIGGER export_download_use_insert BEFORE INSERT ON stewardship_export_download_use
FOR EACH ROW EXECUTE FUNCTION stewardship_export_download_guard_v1();
CREATE TABLE "stewardship_export_cleanup" ("id" uuid NOT NULL PRIMARY KEY, "created_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL, "actor_id" uuid NULL, "correlation_id" uuid NOT NULL, "attempt_id" uuid NOT NULL UNIQUE, "task_id" uuid NOT NULL, "fence" bigint NOT NULL CHECK ("fence" >= 0), CONSTRAINT "export_cleanup_positive_fence" CHECK ("fence" > 0));
ALTER TABLE "stewardship_export_cleanup" ADD CONSTRAINT "stewardship_export_c_attempt_id_5b0beece_fk_stewardsh" FOREIGN KEY ("attempt_id") REFERENCES "stewardship_export_attempt" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "stewardship_export_cleanup" ADD CONSTRAINT "stewardship_export_c_task_id_fb5a6196_fk_stewardsh" FOREIGN KEY ("task_id") REFERENCES "stewardship_task_run" ("id") DEFERRABLE INITIALLY DEFERRED;
CREATE INDEX "stewardship_export_cleanup_correlation_id_7accdc24" ON "stewardship_export_cleanup" ("correlation_id");
CREATE INDEX "stewardship_export_cleanup_task_id_fb5a6196" ON "stewardship_export_cleanup" ("task_id");

CREATE FUNCTION public.stewardship_export_disposable_v1(attempt_uuid uuid)
RETURNS boolean LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    SELECT EXISTS(SELECT 1 FROM stewardship_export_attempt a
        WHERE a.id=attempt_uuid
          AND NOT EXISTS(SELECT 1 FROM stewardship_export_cleanup c WHERE c.attempt_id=a.id)
          AND NOT EXISTS(SELECT 1 FROM stewardship_export_publication p
              WHERE p.attempt_id=a.id
                -- The window's end (#1398): never later than the recorded one.
                AND LEAST(p.expires_at,p.created_at+stewardship_export_window_v1())>clock_timestamp())
          AND NOT EXISTS(SELECT 1 FROM stewardship_task_run t
              WHERE t.id=a.run_id AND t.fence=a.fence AND t.worker_id=a.actor_id
                AND t.state='running' AND t.lease_expires_at>clock_timestamp()))
$$;

CREATE FUNCTION public.stewardship_export_cleanup_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE campaign_uuid uuid;
BEGIN
    PERFORM pg_advisory_xact_lock(736220,1);
    SELECT r.campaign_id INTO campaign_uuid FROM stewardship_export_attempt a
        JOIN stewardship_export_request r ON r.id=a.request_id WHERE a.id=NEW.attempt_id;
    IF campaign_uuid IS NULL OR NOT stewardship_export_admitted_v1(campaign_uuid,true)
       OR NOT stewardship_export_disposable_v1(NEW.attempt_id)
       OR NOT EXISTS(SELECT 1 FROM stewardship_task_run t WHERE t.id=NEW.task_id
           AND t.task_type='report_export_cleanup' AND t.domain_request_id=NEW.attempt_id
           AND t.state='running' AND t.fence=NEW.fence AND t.worker_id=NEW.actor_id
           AND t.lease_expires_at>clock_timestamp())
    THEN RAISE EXCEPTION 'Export cleanup lacks live disposable ownership'
        USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER export_immutable BEFORE UPDATE OR DELETE ON stewardship_export_cleanup
FOR EACH ROW EXECUTE FUNCTION stewardship_export_immutable_v1();
CREATE TRIGGER export_cleanup_insert BEFORE INSERT ON stewardship_export_cleanup
FOR EACH ROW EXECUTE FUNCTION stewardship_export_cleanup_guard_v1();

-- Closing the go-live gate stops export admission for its campaign, so it
-- takes that campaign's transition lock: an export admitted before commits
-- first, and one admitted after sees the gate (#147). The application owners
-- (begin_transition, invalidate_rehearsal) take this lock before any row lock.
-- An ad hoc UPDATE of go_live_gate already holds the credentials row when this
-- trigger runs; export admission never locks that row, so this cannot deadlock
-- with it, but such SQL should still join the global lock first.
CREATE FUNCTION public.stewardship_export_go_live_gate_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF NEW.go_live_gate AND NOT OLD.go_live_gate THEN
        PERFORM stewardship_export_campaign_lock_v1(NEW.campaign_id,true);
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER export_go_live_gate BEFORE UPDATE ON stewardship_campaign_credentials
FOR EACH ROW EXECUTE FUNCTION stewardship_export_go_live_gate_v1();
