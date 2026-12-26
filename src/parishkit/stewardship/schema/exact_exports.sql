-- The latest-data participation export's tables (#3902). Frozen migration 0271
-- drops them and every function here. A fresh install still makes them because
-- 0109 and 0185 alter the tables and 0185 compares these three functions'
-- grants before and after it replaces them; nothing uses them in between.
CREATE TABLE stewardship_exact_export_request (
    id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    actor_id uuid, correlation_id uuid NOT NULL,
    campaign_id uuid NOT NULL REFERENCES stewardship_campaign(id) DEFERRABLE INITIALLY DEFERRED,
    requester_id uuid NOT NULL, request_key uuid NOT NULL,
    task_id uuid NOT NULL UNIQUE REFERENCES stewardship_task_run(id) DEFERRABLE INITIALLY DEFERRED,
    configuration_id uuid NOT NULL REFERENCES stewardship_configuration_version(id) DEFERRABLE INITIALLY DEFERRED,
    population_scope varchar(12) NOT NULL,
    source_id uuid NOT NULL REFERENCES stewardship_source_snapshot(id) DEFERRABLE INITIALLY DEFERRED,
    submission_watermark bigint NOT NULL CHECK(submission_watermark>=0),
    timezone_configuration_id uuid NOT NULL REFERENCES stewardship_campaign_configuration(id) DEFERRABLE INITIALLY DEFERRED,
    through_date date NOT NULL, format varchar(4) NOT NULL, browser_timezone varchar(254) NOT NULL,
    CONSTRAINT exact_export_replay UNIQUE(requester_id,request_key),
    CONSTRAINT exact_export_scope CHECK(population_scope::text = ANY(ARRAY['historical'::varchar::text,'current'::varchar::text])),
    CONSTRAINT exact_export_format CHECK(format::text = ANY(ARRAY['csv'::varchar::text,'png'::varchar::text,'pdf'::varchar::text,'xlsx'::varchar::text]))
);
CREATE INDEX exact_export_correlation ON stewardship_exact_export_request(correlation_id);
CREATE INDEX exact_export_campaign ON stewardship_exact_export_request(campaign_id);
CREATE INDEX exact_export_configuration ON stewardship_exact_export_request(configuration_id);
CREATE INDEX exact_export_source ON stewardship_exact_export_request(source_id);
CREATE INDEX exact_export_timezone ON stewardship_exact_export_request(timezone_configuration_id);
CREATE TABLE stewardship_exact_export_cancel (
    id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    actor_id uuid, correlation_id uuid NOT NULL,
    request_id uuid NOT NULL UNIQUE REFERENCES stewardship_exact_export_request(id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX exact_cancel_correlation ON stewardship_exact_export_cancel(correlation_id);
CREATE TABLE stewardship_exact_export_resolution (
    id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    actor_id uuid, correlation_id uuid NOT NULL,
    request_id uuid NOT NULL UNIQUE REFERENCES stewardship_exact_export_request(id) DEFERRABLE INITIALLY DEFERRED,
    export_id uuid NOT NULL UNIQUE REFERENCES stewardship_export_request(id) DEFERRABLE INITIALLY DEFERRED,
    fact_set_id uuid NOT NULL REFERENCES stewardship_daily_fact_set(id) DEFERRABLE INITIALLY DEFERRED,
    run_id uuid NOT NULL REFERENCES stewardship_task_run(id) DEFERRABLE INITIALLY DEFERRED,
    fence bigint NOT NULL CHECK(fence>=0), worker_id uuid NOT NULL
);
CREATE INDEX exact_resolution_correlation ON stewardship_exact_export_resolution(correlation_id);
CREATE INDEX exact_resolution_facts ON stewardship_exact_export_resolution(fact_set_id);
CREATE INDEX exact_resolution_run ON stewardship_exact_export_resolution(run_id);

CREATE FUNCTION public.stewardship_exact_matches_v1(request_uuid uuid, fact_uuid uuid)
RETURNS boolean LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    SELECT EXISTS(SELECT 1 FROM stewardship_exact_export_request r
        JOIN stewardship_daily_fact_set f ON f.id=fact_uuid
        WHERE r.id=request_uuid AND
          ROW(r.campaign_id,r.population_scope,r.source_id,r.submission_watermark,
              r.review_watermark,r.timezone_configuration_id,r.through_date)=
          ROW(f.campaign_id,f.population_scope,f.source_id,f.submission_watermark,
              f.review_watermark,f.timezone_configuration_id,f.through_date))
$$;

CREATE FUNCTION public.stewardship_exact_claimable_v1(request_uuid uuid)
RETURNS boolean LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    SELECT EXISTS(SELECT 1 FROM stewardship_exact_export_request r WHERE r.id=request_uuid
      -- Root claiming commits before generation allocation. Serialize identical
      -- exact keys even during that gap, without assuming broker FIFO ordering.
      AND NOT EXISTS(SELECT 1 FROM stewardship_exact_export_request other
        JOIN stewardship_task_run t ON t.root_id=other.task_id
        WHERE other.task_id<>r.task_id AND t.state='running'
          AND ROW(other.campaign_id,other.population_scope,other.source_id,
              other.submission_watermark,other.review_watermark,
              other.timezone_configuration_id,other.through_date)=
            ROW(r.campaign_id,r.population_scope,r.source_id,
              r.submission_watermark,r.review_watermark,
              r.timezone_configuration_id,r.through_date))
      -- Do not overtake an ordinary owner that has claimed but not frozen yet.
      AND NOT EXISTS(SELECT 1 FROM stewardship_fact_demand d
        JOIN stewardship_task_run t ON t.domain_request_id=d.id AND t.task_type='report_facts'
        WHERE d.campaign_id=r.campaign_id AND d.population_scope=r.population_scope
          AND t.state='running' AND d.claimed_generation_id IS NULL)
      AND NOT EXISTS(SELECT 1 FROM stewardship_daily_fact_set f
        JOIN stewardship_task_run owner ON owner.id=f.task_id
        WHERE ROW(r.campaign_id,r.population_scope,r.source_id,r.submission_watermark,
                r.review_watermark,r.timezone_configuration_id,r.through_date)=
            ROW(f.campaign_id,f.population_scope,f.source_id,f.submission_watermark,
                f.review_watermark,f.timezone_configuration_id,f.through_date) AND f.state<>'ready'
          AND owner.root_id<>r.task_id
          AND EXISTS(SELECT 1 FROM stewardship_task_run live
            WHERE live.root_id=owner.root_id AND live.state IN ('queued','running','retry_wait','abandoned'))))
$$;

CREATE FUNCTION public.stewardship_exact_request_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(736220,1);
    IF NEW.actor_id IS DISTINCT FROM NEW.requester_id
      OR NOT stewardship_export_authorized_v1(NEW.requester_id)
      OR NOT stewardship_export_admitted_v1(NEW.campaign_id,true)
      OR NOT EXISTS(SELECT 1 FROM stewardship_system_configuration
        WHERE active_configuration_id=NEW.configuration_id)
      OR NOT EXISTS(SELECT 1 FROM stewardship_campaign c
        JOIN stewardship_campaign_configuration p ON p.id=c.active_configuration_id
        JOIN stewardship_source_current s ON s.snapshot_id=NEW.source_id
        WHERE c.id=NEW.campaign_id AND p.id=NEW.timezone_configuration_id
          -- Today, capped at the report end: the end date, or the day of the
          -- newest live response under the watermark (0192, #2298).
          AND NEW.through_date=least(greatest(p.end_date,(SELECT max((r.submitted_at
              AT TIME ZONE stewardship_timezone_name_v1(p.timezone))::date)
            FROM stewardship_submission r WHERE r.campaign_id=NEW.campaign_id AND r.mode='live'
              AND r.campaign_sequence<=NEW.submission_watermark)),
            (stewardship_campaign_now_v1() AT TIME ZONE stewardship_timezone_name_v1(p.timezone))::date))
      OR NEW.submission_watermark<>coalesce((SELECT max(campaign_sequence)
        FROM stewardship_submission WHERE campaign_id=NEW.campaign_id AND mode='live'),0)
      -- The campaign's current pledge review watermark too (0185, #2202).
      OR NEW.review_watermark<>public.stewardship_pledge_review_watermark_v1(NEW.campaign_id)
      OR NOT EXISTS(SELECT 1 FROM pg_timezone_names
        WHERE name=stewardship_timezone_name_v1(NEW.browser_timezone))
      OR NOT EXISTS(SELECT 1 FROM stewardship_task_run WHERE id=NEW.task_id
        AND root_id=id AND task_type='report_exact_export' AND domain_request_id=NEW.id
        AND initiated_by_id=NEW.requester_id AND idempotency_key=NEW.id::text AND state='queued')
    THEN RAISE EXCEPTION 'Exact export lacks frozen authorized input/task binding'
        USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
