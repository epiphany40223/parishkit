-- Fresh-install BG-10 records. No provider authority follows from an incident.
CREATE TABLE "stewardship_ops_incident" (
    "id" uuid NOT NULL PRIMARY KEY,
    "created_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL,
    "actor_id" uuid NULL, "correlation_id" uuid NOT NULL,
    "updated_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL,
    "version" bigint NOT NULL CHECK ("version" >= 0),
    "kind" varchar(32) NOT NULL, "signal_level" varchar(8) NOT NULL,
    "action" varchar(8) DEFAULT 'observe' NOT NULL,
    "suppression_seconds" integer NOT NULL CHECK ("suppression_seconds" >= 0),
    "escalation_seconds" integer NOT NULL CHECK ("escalation_seconds" >= 0),
    "level" varchar(8) DEFAULT 'WARNING' NOT NULL,
    "first_seen" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL,
    "last_seen" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL,
    "occurrences" bigint DEFAULT 1 NOT NULL CHECK ("occurrences" >= 0),
    "last_notice_at" timestamp with time zone NULL,
    "resolved_at" timestamp with time zone NULL
);
CREATE TABLE "stewardship_ops_notice" (
    "id" uuid NOT NULL PRIMARY KEY,
    "created_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL,
    "actor_id" uuid NULL, "correlation_id" uuid NOT NULL,
    "incident_id" uuid NOT NULL,
    "incident_version" bigint NOT NULL CHECK ("incident_version" >= 0),
    "phase" varchar(9) NOT NULL, "level" varchar(8) NOT NULL,
    "first_seen" timestamp with time zone NOT NULL,
    "observed_at" timestamp with time zone NOT NULL,
    "occurrences" bigint NOT NULL CHECK ("occurrences" >= 0),
    CONSTRAINT "ops_notice_version" UNIQUE ("incident_id", "incident_version"),
    CONSTRAINT "ops_notice_phase" CHECK ("phase"::text = ANY(ARRAY[('opened'::varchar)::text, ('escalated'::varchar)::text, ('repeated'::varchar)::text, ('resolved'::varchar)::text])),
    CONSTRAINT "ops_notice_shape" CHECK (("level"::text = ANY(ARRAY[('WARNING'::varchar)::text, ('CRITICAL'::varchar)::text]) AND "incident_version" >= 1 AND "occurrences" >= 1 AND "observed_at" >= ("first_seen")))
);
ALTER TABLE "stewardship_ops_incident" ADD CONSTRAINT "stewardship_jobs_operationalincident_positive_version" CHECK ("version" >= 1);
CREATE UNIQUE INDEX "ops_incident_active_kind" ON "stewardship_ops_incident" ("kind") WHERE "resolved_at" IS NULL;
ALTER TABLE "stewardship_ops_incident" ADD CONSTRAINT "ops_incident_kind" CHECK ("kind"::text = ANY(ARRAY[('database_unavailable'::varchar)::text, ('storage_integrity'::varchar)::text, ('task_failed'::varchar)::text, ('system_failure'::varchar)::text, ('source_refresh_failed'::varchar)::text, ('source_stale'::varchar)::text, ('source_tenant_mismatch'::varchar)::text, ('source_destructive_change'::varchar)::text, ('mail_provider_unavailable'::varchar)::text, ('scheduler_lag'::varchar)::text, ('worker_unavailable'::varchar)::text, ('admin_abuse'::varchar)::text, ('family_abuse'::varchar)::text, ('limiter_unavailable'::varchar)::text, ('limiter_state_lost'::varchar)::text, ('publication_ambiguous'::varchar)::text, ('production_cleanup_failed'::varchar)::text, ('backup_rpo_breach'::varchar)::text, ('backup_offsite_failed'::varchar)::text, ('backup_key_changed'::varchar)::text, ('source_retention_failing'::varchar)::text, ('purge_inconsistency'::varchar)::text, ('purge_cleanup_failed'::varchar)::text, ('automation_approved'::varchar)::text, ('automation_irreversible'::varchar)::text, ('automation_policy_change'::varchar)::text, ('automation_refused'::varchar)::text, ('web_unhealthy'::varchar)::text, ('family_submit_failed'::varchar)::text, ('update_failed'::varchar)::text, ('update_checks_stopped'::varchar)::text, ('disk_low'::varchar)::text, ('mail_preparation_failed'::varchar)::text, ('send_emails_failed'::varchar)::text, ('backup_key_unusable'::varchar)::text, ('retry_refusal_unrecorded'::varchar)::text, ('families_lost'::varchar)::text, ('clock_set_back'::varchar)::text]));
ALTER TABLE "stewardship_ops_incident" ADD CONSTRAINT "ops_incident_levels" CHECK ("level"::text = ANY(ARRAY[('WARNING'::varchar)::text, ('CRITICAL'::varchar)::text]) AND "signal_level"::text = ANY(ARRAY[('WARNING'::varchar)::text, ('CRITICAL'::varchar)::text]));
ALTER TABLE "stewardship_ops_incident" ADD CONSTRAINT "ops_incident_action" CHECK ("action"::text = ANY(ARRAY[('observe'::varchar)::text, ('remind'::varchar)::text, ('resolve'::varchar)::text]));
ALTER TABLE "stewardship_ops_incident" ADD CONSTRAINT "ops_incident_windows" CHECK ("suppression_seconds">=60 AND "suppression_seconds"<=86400 AND ("escalation_seconds">=60 AND "escalation_seconds"<=86400));
ALTER TABLE "stewardship_ops_incident" ADD CONSTRAINT "ops_incident_shape" CHECK (("occurrences" >= 1 AND "last_seen" >= ("first_seen") AND ("resolved_at" IS NULL OR "resolved_at" >= ("last_seen")) AND (("last_notice_at" IS NULL AND "level" = 'WARNING' AND NOT ("kind" = 'families_lost')) OR ("kind" = 'families_lost' AND "last_notice_at" >= ("first_seen") AND "level" = 'WARNING' AND "last_notice_at" IS NOT NULL) OR ("last_notice_at" >= ("first_seen") AND "level" = 'CRITICAL' AND "last_notice_at" IS NOT NULL))));
CREATE INDEX "stewardship_ops_incident_correlation_id_baa1e1c5" ON "stewardship_ops_incident" ("correlation_id");
ALTER TABLE "stewardship_ops_notice" ADD CONSTRAINT "stewardship_ops_noti_incident_id_b186382a_fk_stewardsh" FOREIGN KEY ("incident_id") REFERENCES "stewardship_ops_incident" ("id") DEFERRABLE INITIALLY DEFERRED;
CREATE INDEX "stewardship_ops_notice_correlation_id_e90123e8" ON "stewardship_ops_notice" ("correlation_id");
CREATE INDEX "stewardship_ops_notice_incident_id_b186382a" ON "stewardship_ops_notice" ("incident_id");

CREATE FUNCTION public.stewardship_ops_incident_mutable_v1()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW."id" IS DISTINCT FROM OLD."id"
       OR NEW."created_at" IS DISTINCT FROM OLD."created_at"
       OR NEW."kind" IS DISTINCT FROM OLD."kind"
       OR NEW."first_seen" IS DISTINCT FROM OLD."first_seen"
       OR NEW."suppression_seconds" IS DISTINCT FROM OLD."suppression_seconds"
       OR NEW."escalation_seconds" IS DISTINCT FROM OLD."escalation_seconds" THEN
        RAISE EXCEPTION 'Record identity and bindings are immutable' USING ERRCODE='23514';
    END IF;
    IF NEW.version IS DISTINCT FROM OLD.version + 1 THEN
        RAISE EXCEPTION 'Every update must advance the record version' USING ERRCODE='23514';
    END IF;
    NEW.updated_at := statement_timestamp();
    RETURN NEW;
END;
$$;
CREATE TRIGGER stewardship_ops_incident_mutable_guard_v1
BEFORE UPDATE ON public.stewardship_ops_incident
FOR EACH ROW EXECUTE FUNCTION public.stewardship_ops_incident_mutable_v1();

CREATE FUNCTION public.stewardship_ops_notice_immutable_v1()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Historical records are append-only' USING ERRCODE='23514';
END;
$$;
CREATE TRIGGER stewardship_ops_notice_immutable_guard_v1
BEFORE UPDATE OR DELETE ON public.stewardship_ops_notice
FOR EACH ROW EXECUTE FUNCTION public.stewardship_ops_notice_immutable_v1();

CREATE FUNCTION public.stewardship_ops_incident_state_v1()
RETURNS trigger LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE instant timestamptz := statement_timestamp();
        repeat_gap interval;
BEGIN
    IF TG_OP='DELETE' THEN
        RAISE EXCEPTION 'Operational episode history cannot be deleted' USING ERRCODE='23514';
    END IF;
    -- Web observes authentication signals and, for the Admin automation
    -- interface, the four automation kinds (approval, refused use, policy
    -- changes and irreversible actions taken through a session).
    IF session_user='pk_stewardship_web' AND NEW.kind NOT IN
      ('limiter_unavailable','limiter_state_lost','admin_abuse','family_abuse',
       'automation_approved','automation_irreversible','automation_policy_change',
       'automation_refused') THEN
        RAISE EXCEPTION 'Web operational signals are limited to authentication and automation' USING ERRCODE='23514';
    END IF;
    IF TG_OP='INSERT' THEN
        IF NEW.version<>1 OR NEW.action<>'observe' OR NEW.occurrences<>1
           OR NEW.level<>'WARNING' OR NEW.last_notice_at IS NOT NULL
           OR NEW.resolved_at IS NOT NULL OR NEW.first_seen>instant
           OR NOT isfinite(NEW.first_seen) OR NEW.first_seen<'0001-01-01T00:00:00Z'::timestamptz
           OR NEW.last_seen IS DISTINCT FROM NEW.first_seen THEN
            RAISE EXCEPTION 'Operational episode must start with one observation' USING ERRCODE='23514';
        END IF;
        NEW.level := NEW.signal_level;
        -- Families lost in a refresh (#4052) are told at once as a WARNING, the
        -- one kind that is: a real clean-up can look the same.
        IF NEW.level='CRITICAL' OR NEW.kind='families_lost' THEN
            NEW.last_notice_at := NEW.first_seen;
        END IF;
        RETURN NEW;
    END IF;
    -- A clock that ran ahead and was put back: the episode stands still until
    -- the clock has passed it again. Refusing the change would undo the whole
    -- collection, and with it every other alert, each minute (#3766).
    instant := GREATEST(instant, OLD.last_seen);
    -- The writer supplies a signal, not a forged count, time or notification.
    IF OLD.resolved_at IS NOT NULL
       OR ROW(NEW.level,NEW.last_seen,NEW.occurrences,NEW.last_notice_at,NEW.resolved_at)
          IS DISTINCT FROM ROW(OLD.level,OLD.last_seen,OLD.occurrences,OLD.last_notice_at,OLD.resolved_at) THEN
        RAISE EXCEPTION 'Operational episode derived state is owner controlled' USING ERRCODE='23514';
    END IF;
    -- The pause after the last notice, before the next one (below).
    repeat_gap := LEAST(make_interval(secs=>86400),
        GREATEST(make_interval(secs=>OLD.suppression_seconds),
                 OLD.last_notice_at-OLD.first_seen));
    IF NEW.action='resolve' THEN
        IF NEW.signal_level IS DISTINCT FROM OLD.signal_level THEN
            RAISE EXCEPTION 'Recovery cannot replace the observation' USING ERRCODE='23514';
        END IF;
        NEW.resolved_at := instant;
        -- A backup key change is announced once (#2637): its end sends
        -- nothing, so its last notice time stays the one it sent.
        -- So does that of Families lost in a refresh (#4052).
        IF OLD.last_notice_at IS NOT NULL
           AND OLD.kind<>'backup_key_changed' AND OLD.kind<>'families_lost' THEN
            -- Nor does the end of a kind that ends by six quiet hours (#3766;
            -- QUIET_KINDS in jobs/operational_policy.py).
            IF OLD.kind NOT IN ('task_failed','storage_integrity','system_failure','retry_refusal_unrecorded') THEN
                NEW.last_notice_at := instant;
            END IF;
        END IF;
    ELSIF NEW.action='remind' THEN
        -- A failure in the pause between repeats sends nothing, and nothing
        -- observes it again. It is told when the pause is over or, for a kind
        -- that ends by six quiet hours, just before it ends (#3766;
        -- reminder_due and TOLD_LATER_KINDS in jobs/operational_policy.py).
        -- It counts no observation, and one notice tells of the whole pause.
        IF NEW.signal_level IS DISTINCT FROM OLD.signal_level
           OR OLD.level<>'CRITICAL' OR OLD.last_seen<=OLD.last_notice_at
           OR OLD.kind NOT IN
              ('task_failed','storage_integrity','system_failure','retry_refusal_unrecorded',
               'backup_key_unusable','production_cleanup_failed','family_submit_failed')
           OR NOT (instant-OLD.last_notice_at >= repeat_gap
               OR (OLD.kind IN ('task_failed','storage_integrity','system_failure','retry_refusal_unrecorded')
                   AND instant-OLD.last_seen >= make_interval(hours=>6))) THEN
            RAISE EXCEPTION 'Operational episode has nothing to tell yet' USING ERRCODE='23514';
        END IF;
        NEW.last_notice_at := instant;
    ELSIF NEW.action='observe' THEN
        NEW.last_seen := instant;
        NEW.occurrences := CASE WHEN OLD.occurrences=9223372036854775807
            THEN OLD.occurrences ELSE OLD.occurrences+1 END;
        -- Families lost in a refresh were told when the episode opened: it
        -- stays a WARNING, and neither escalates nor repeats (#4052).
        IF OLD.kind<>'families_lost' AND (OLD.level='CRITICAL' OR NEW.signal_level='CRITICAL'
           OR instant-OLD.first_seen >= make_interval(secs=>OLD.escalation_seconds)) THEN
            NEW.level := 'CRITICAL';
            -- A backup key change is announced once (#2637), when it opens
            -- CRITICAL or escalates; its episode stays open for the two-day
            -- key-change window as a reminder and never repeats.
            -- Every other kind repeats with backoff (#2986): the gap after
            -- its last notice is the episode's age at that notice, at least
            -- its bound suppression window and at most a day, as repeat_gap
            -- in jobs/operational_policy.py decides. Overdue parish data
            -- (source_stale) skips a due repeat while an open refresh
            -- failure (source_refresh_failed), its usual cause, has sent a
            -- notice within that same gap: one cause sends one stream of
            -- reminders, yet every gap still carries a reminder from one of
            -- the two. (The failure re-notifies only on another final
            -- failure, and source health checks its recovery only once data
            -- is no longer overdue, so holding for as long as it is open
            -- could silence overdue data all night.)
            IF OLD.level='WARNING'
               OR (OLD.kind<>'backup_key_changed'
                   AND instant-OLD.last_notice_at >= repeat_gap
                   AND NOT (OLD.kind='source_stale' AND EXISTS (
                       SELECT 1 FROM public.stewardship_ops_incident f
                       WHERE f.kind='source_refresh_failed' AND f.resolved_at IS NULL
                         AND f.last_notice_at > instant-repeat_gap))) THEN
                NEW.last_notice_at := instant;
            END IF;
        END IF;
    ELSE
        RAISE EXCEPTION 'Unknown operational episode action' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER stewardship_ops_incident_state_guard
BEFORE INSERT OR UPDATE OR DELETE ON public.stewardship_ops_incident
FOR EACH ROW EXECUTE FUNCTION public.stewardship_ops_incident_state_v1();

CREATE FUNCTION public.stewardship_ops_incident_notice_v1()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE notice_phase text;
BEGIN
    -- A CRITICAL episode, and Families lost in a refresh, a WARNING (#4052).
    IF TG_OP='INSERT' AND NEW.last_notice_at IS NOT NULL THEN notice_phase := 'opened';
    ELSIF TG_OP='UPDATE' THEN
        IF NEW.resolved_at IS NOT NULL THEN
            -- A backup key change is announced once (#2637): no notice
            -- when its key-change window ends.
            -- Families lost in a refresh are told once too (#4052).
            IF OLD.last_notice_at IS NOT NULL
               AND NEW.kind<>'backup_key_changed' AND NEW.kind<>'families_lost' THEN
                -- Nor when six quiet hours end an episode (#3766).
                IF NEW.kind NOT IN ('task_failed','storage_integrity','system_failure','retry_refusal_unrecorded') THEN
                    notice_phase := 'resolved';
                END IF;
            END IF;
        ELSIF OLD.level='WARNING' AND NEW.level='CRITICAL' THEN
            notice_phase := 'escalated';
        ELSIF NEW.last_notice_at IS DISTINCT FROM OLD.last_notice_at THEN
            notice_phase := 'repeated';
        END IF;
    END IF;
    IF notice_phase IS NOT NULL THEN
        INSERT INTO public.stewardship_ops_notice
            (id,actor_id,correlation_id,incident_id,incident_version,phase,
             level,first_seen,observed_at,occurrences)
        VALUES (gen_random_uuid(),NEW.actor_id,NEW.correlation_id,NEW.id,NEW.version,
            notice_phase,NEW.level,NEW.first_seen,
            coalesce(NEW.resolved_at,NEW.last_seen),NEW.occurrences);
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER stewardship_ops_incident_notice
AFTER INSERT OR UPDATE ON public.stewardship_ops_incident
FOR EACH ROW EXECUTE FUNCTION public.stewardship_ops_incident_notice_v1();

CREATE FUNCTION public.stewardship_ops_notice_binding_v1()
RETURNS trigger LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF pg_trigger_depth()<>2 OR NOT EXISTS (
        SELECT 1 FROM public.stewardship_ops_incident i
        WHERE i.id=NEW.incident_id AND i.version=NEW.incident_version
        AND i.level=NEW.level AND i.first_seen=NEW.first_seen
        AND coalesce(i.resolved_at,i.last_seen)=NEW.observed_at
        AND i.occurrences=NEW.occurrences AND i.correlation_id=NEW.correlation_id
        AND i.last_notice_at IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'Operational notice requires its atomic episode transition' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER stewardship_ops_notice_binding
BEFORE INSERT ON public.stewardship_ops_notice
FOR EACH ROW EXECUTE FUNCTION public.stewardship_ops_notice_binding_v1();

REVOKE ALL ON FUNCTION public.stewardship_ops_incident_notice_v1() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.stewardship_ops_incident_state_v1() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.stewardship_ops_notice_binding_v1() FROM PUBLIC;

-- Critical SQL producers are consumed exactly once, not missed by a Python hook.
CREATE TABLE "stewardship_ops_log_receipt" (
    "id" uuid NOT NULL PRIMARY KEY,
    "created_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL,
    "actor_id" uuid NULL, "correlation_id" uuid NOT NULL,
    "log_id" uuid NOT NULL UNIQUE, "incident_id" uuid NOT NULL,
    "incident_version" bigint NOT NULL CHECK ("incident_version" >= 0),
    "run_id" uuid NOT NULL, "fence" bigint NOT NULL CHECK ("fence" >= 0),
    "worker_id" uuid NOT NULL,
    CONSTRAINT "ops_log_receipt_version" CHECK (("incident_version" >= 1 AND "fence" >= 1))
);
ALTER TABLE "stewardship_ops_log_receipt" ADD CONSTRAINT "stewardship_ops_log__log_id_70e6fcd8_fk_stewardsh" FOREIGN KEY ("log_id") REFERENCES "stewardship_operational_log" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "stewardship_ops_log_receipt" ADD CONSTRAINT "stewardship_ops_log__incident_id_74efd4e9_fk_stewardsh" FOREIGN KEY ("incident_id") REFERENCES "stewardship_ops_incident" ("id") DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE "stewardship_ops_log_receipt" ADD CONSTRAINT "stewardship_ops_log__run_id_1fa0689a_fk_stewardsh" FOREIGN KEY ("run_id") REFERENCES "stewardship_task_run" ("id") DEFERRABLE INITIALLY DEFERRED;
CREATE INDEX "stewardship_ops_log_receipt_correlation_id_96edbfa2" ON "stewardship_ops_log_receipt" ("correlation_id");
CREATE INDEX "stewardship_ops_log_receipt_incident_id_74efd4e9" ON "stewardship_ops_log_receipt" ("incident_id");
CREATE INDEX "stewardship_ops_log_receipt_run_id_1fa0689a" ON "stewardship_ops_log_receipt" ("run_id");

CREATE FUNCTION public.stewardship_ops_log_receipt_immutable_v1()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Historical records are append-only' USING ERRCODE='23514';
END;
$$;
CREATE TRIGGER stewardship_ops_log_receipt_immutable_guard_v1
BEFORE UPDATE OR DELETE ON public.stewardship_ops_log_receipt
FOR EACH ROW EXECUTE FUNCTION public.stewardship_ops_log_receipt_immutable_v1();

CREATE FUNCTION public.stewardship_ops_log_receipt_binding_v1()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.stewardship_task_run r
        JOIN public.stewardship_operational_log l ON l.id=NEW.log_id
        JOIN public.stewardship_ops_incident i ON i.id=NEW.incident_id
        WHERE r.id=NEW.run_id AND r.task_type='operational_collect'
        AND r.state='running' AND r.fence=NEW.fence AND r.worker_id=NEW.worker_id
        AND r.lease_expires_at>clock_timestamp()
        AND l.level='CRITICAL' AND l.correlation_id=NEW.correlation_id
        AND i.version=NEW.incident_version AND i.level='CRITICAL' AND i.resolved_at IS NULL
        AND i.correlation_id=NEW.correlation_id AND (i.kind=CASE l.event
            WHEN 'task_failed' THEN 'task_failed'
            WHEN 'fact_drift' THEN 'storage_integrity'
            WHEN 'source_refresh_invalid' THEN 'source_refresh_failed'
            WHEN 'source_tenant_mismatch' THEN 'source_tenant_mismatch'
            WHEN 'source_destructive_change' THEN 'source_destructive_change'
            WHEN 'source_refresh_held' THEN 'source_refresh_failed'
            WHEN 'source_credential_failed' THEN 'source_refresh_failed'
            WHEN 'source_provider_failed' THEN 'source_refresh_failed'
            WHEN 'mail_provider_failed' THEN 'mail_provider_unavailable'
            WHEN 'campaign_boundary_lag' THEN 'scheduler_lag'
            WHEN 'due_work_lag' THEN 'scheduler_lag'
            WHEN 'production_cleanup_failed' THEN 'production_cleanup_failed'
            WHEN 'web_unhealthy' THEN 'web_unhealthy'
            WHEN 'family_submit_failed' THEN 'family_submit_failed'
            WHEN 'backup_key_unusable' THEN 'backup_key_unusable'
            WHEN 'retry_refusal_unrecorded' THEN 'retry_refusal_unrecorded'
            ELSE 'system_failure' END
            -- The release before #3766 files these two as system_failure. If it
            -- runs on this schema, refusing that would stop every alert.
            OR (i.kind='system_failure'
                AND l.event IN ('backup_key_unusable','retry_refusal_unrecorded')))
    ) THEN
        RAISE EXCEPTION 'Critical log intake requires exact current ownership' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER stewardship_ops_log_receipt_binding
BEFORE INSERT ON public.stewardship_ops_log_receipt
FOR EACH ROW EXECUTE FUNCTION public.stewardship_ops_log_receipt_binding_v1();
REVOKE ALL ON FUNCTION public.stewardship_ops_log_receipt_binding_v1() FROM PUBLIC;
