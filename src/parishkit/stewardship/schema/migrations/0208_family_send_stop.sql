-- Frozen forward migration file 0208 (the repository-wide file sequence):
-- Stop this send (#531; background-processing spec "Stopping a Family
-- send"). This file is installed by the Django migration that names it in
-- FROZEN_SQL and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and
-- checks that its copy of the replaced view equals the fresh-install
-- baseline's (schema/delivery_recovery.sql). Reversing needs its own
-- forward migration.
--
-- An Administrator stops one Family send: one revision of one invitation
-- or reminder schedule, in one mode and Production cycle. Until now nothing
-- cancelled one send: a schedule edit refuses while any email of the
-- revision is being submitted, which is nearly always the case during a
-- bulk send, and planning would owe the unreached Families the same send
-- again. This file adds:
--   stewardship_family_send_stop                 new: the immutable stop
--                                                record (model
--                                                FamilySendStop), unique
--                                                per send and, in Testing,
--                                                per rehearsal
--   stewardship_family_send_stop_rows_v1         new: each occurrence of a
--                                                send and what a stop does
--                                                with it now (private)
--   stewardship_family_send_stop_impact_v1       new: those rows' counts,
--                                                the preview the web login
--                                                reads (counts only)
--   stewardship_family_send_stop_guard_v1        new: admits a stop row
--                                                only for a live
--                                                Administrator session, as
--                                                the pause control does,
--                                                and for the current send
--   stewardship_family_send_stop_effect_v1       new: in the same
--                                                transaction, skips the
--                                                send's unused pending and
--                                                running occurrences as
--                                                send_stopped, cancels
--                                                their unsent email and
--                                                waiting tasks
--   stewardship_family_send_stopped_v1           new: whether one send is
--                                                stopped, the predicate the
--                                                two below read (also in the
--                                                baseline, as the view
--                                                needs it there)
--   stewardship_family_send_stop_occurrence_v1   new: refuses a new
--                                                occurrence of a stopped
--                                                send and any move of one
--                                                to running, whoever
--                                                planned it
--   stewardship_delivery_family_recovery         the paused-delivery resume
--                                                plan (0099's view): it
--                                                materializes nothing for a
--                                                stopped send, skips its
--                                                pending occurrences as
--                                                send_stopped and holds a
--                                                stopped invitation's
--                                                reminders as
--                                                initial_unfulfilled
-- Work in flight is left to its owner and never cancelled under it: an
-- email being submitted, or not sure it arrived, keeps its outcome. The
-- planning, dispatch and bulk send changes that finish the stop are Python
-- (family_schedule_planning, family_mail_dispatch, family_mail_bulk).
-- Family codes and links are never touched.
--
-- The new functions pin their search_path. The guard, the effect, the
-- occurrence trigger and the two readers are SECURITY DEFINER: the guard
-- reads sessions and authority as the pause guard does, the effect writes
-- occurrences, outbox and task rows as the schedule cancellation does, and
-- the trigger and readers read the private stop and work rows for logins
-- that have no grant on them. The predicate is an invoker: the recovery
-- view depends on it rather than on the table, so the users-swap tests can
-- drop and remake the table under the view. No definer here is executable
-- by PUBLIC. The predicate is: a view checks EXECUTE on the functions it
-- calls against the login querying it, so every login granted the resume
-- plan or its summary (web, the inspection login) must be able to call
-- it, and as an invoker it reads only what that login's own grants on the
-- stop and credentials tables allow. CREATE OR REPLACE VIEW keeps
-- the recovery view's columns, owner and grants and the summary built on
-- it. The table, its indexes and the triggers are made only if missing, so
-- those tests can run the file again once they drop its functions. The
-- file ends with a DO block that refuses to commit unless all of it is
-- installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- Django's DDL for the model (FamilySendStop), in PostgreSQL's deparsed
-- form, with its foreign keys inline so the file runs again whole.
CREATE TABLE IF NOT EXISTS "stewardship_family_send_stop" ("id" uuid NOT NULL PRIMARY KEY, "created_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL, "actor_id" uuid NULL, "correlation_id" uuid NOT NULL, "campaign_id" uuid NOT NULL, "definition_id" uuid NOT NULL, "revision_id" uuid NOT NULL, "mode" varchar(16) NOT NULL, "production_cycle" bigint NOT NULL CHECK ((production_cycle >= 0)), "rehearsal_epoch_id" uuid NULL, "session_id" uuid NOT NULL, "authenticated_at" timestamp with time zone NOT NULL, "preview_at" timestamp with time zone NOT NULL, "expires_at" timestamp with time zone NOT NULL, "expected_runtime_version" bigint NOT NULL CHECK ((expected_runtime_version >= 0)), "impact" jsonb NOT NULL,
    CONSTRAINT "family_send_stop_once" UNIQUE NULLS NOT DISTINCT ("definition_id", "revision_id", "mode", "production_cycle", "rehearsal_epoch_id"),
    CONSTRAINT "family_send_stop_mode" CHECK (((mode)::text = ANY ((ARRAY['testing'::character varying, 'production'::character varying])::text[]))),
    CONSTRAINT "family_send_stop_cycle" CHECK ((((mode)::text = 'production'::text) OR (production_cycle = 0))),
    CONSTRAINT "family_send_stop_version" CHECK ((expected_runtime_version >= 1)),
    CONSTRAINT "family_send_stop_epoch" CHECK ((((mode)::text = 'testing'::text) OR (rehearsal_epoch_id IS NULL))),
    CONSTRAINT "stewardship_family_s_campaign_id_1fa4ae05_fk_stewardsh" FOREIGN KEY ("campaign_id") REFERENCES "stewardship_campaign" ("id") DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT "stewardship_family_s_definition_id_abfedd19_fk_stewardsh" FOREIGN KEY ("definition_id") REFERENCES "stewardship_schedule_definition" ("id") DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT "stewardship_family_s_revision_id_1cec77bc_fk_stewardsh" FOREIGN KEY ("revision_id") REFERENCES "stewardship_schedule_revision" ("id") DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT "stewardship_family_s_rehearsal_epoch_id_c6e30988_fk_stewardsh" FOREIGN KEY ("rehearsal_epoch_id") REFERENCES "stewardship_rehearsal_epoch" ("id") DEFERRABLE INITIALLY DEFERRED);
CREATE INDEX IF NOT EXISTS "stewardship_family_send_stop_correlation_id_db775713" ON "stewardship_family_send_stop" ("correlation_id");
CREATE INDEX IF NOT EXISTS "stewardship_family_send_stop_campaign_id_1fa4ae05" ON "stewardship_family_send_stop" ("campaign_id");
CREATE INDEX IF NOT EXISTS "stewardship_family_send_stop_definition_id_abfedd19" ON "stewardship_family_send_stop" ("definition_id");
CREATE INDEX IF NOT EXISTS "stewardship_family_send_stop_revision_id_1cec77bc" ON "stewardship_family_send_stop" ("revision_id");
CREATE INDEX IF NOT EXISTS "stewardship_family_send_stop_rehearsal_epoch_id_c6e30988" ON "stewardship_family_send_stop" ("rehearsal_epoch_id");
REVOKE ALL ON public.stewardship_family_send_stop FROM PUBLIC;

-- Each occurrence of one send and what a stop does with it right now:
--   skip      pending or running, and no worker uses it (the schedule work
--             view does not mark it blocking): the stop skips it;
--   cancel    the same, with a prepared email still unsent (pending or
--             retry_wait): the stop skips it and cancels that email;
--   sending   its email is being handed to the mail service: its outcome
--             is recorded normally;
--   unknown   its email may have arrived: an Administrator resolves it;
--   busy      pending or running, but a worker uses it (a preparation or
--             delivery claim): that worker finds the stop when it plans;
--   settled   anything else (sent, failed, skipped, coalesced).
-- The schedule work view's blocking test is the one a schedule edit uses
-- (stewardship_schedule_cancel_v1), so a stop never cancels what an edit
-- would refuse to.
CREATE FUNCTION public.stewardship_family_send_stop_rows_v1(
    definition uuid, revision uuid, send_mode text, cycle bigint
) RETURNS TABLE(occurrence_id uuid, outbox_id uuid, bucket text)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT o.id, o.outbox_id, CASE
        WHEN o.state='delivery_unknown' OR m.state='delivery_unknown' THEN 'unknown'
        WHEN m.state='submitting' THEN 'sending'
        WHEN o.state NOT IN ('pending','running') THEN 'settled'
        WHEN w.blocking THEN 'busy'
        WHEN m.state IN ('pending','retry_wait') THEN 'cancel'
        ELSE 'skip' END
    FROM public.stewardship_schedule_occurrence o
    JOIN public.stewardship_schedule_work_row w ON w.id=o.id
    LEFT JOIN public.stewardship_outbox_message m ON m.id=o.outbox_id
    WHERE o.definition_id=$1 AND o.revision_id=$2 AND o.mode=$3
      AND o.production_cycle=$4
$$;
REVOKE ALL ON FUNCTION public.stewardship_family_send_stop_rows_v1(uuid,uuid,text,bigint)
    FROM PUBLIC;

-- The counts a stop of this send would apply now, and those it leaves in
-- flight. The preview (web) and the guard read this one definition, so the
-- preview and what a stop records cannot drift. Counts only.
CREATE FUNCTION public.stewardship_family_send_stop_impact_v1(
    definition uuid, revision uuid, send_mode text, cycle bigint
) RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT jsonb_build_object(
        'skipped',count(*) FILTER (WHERE bucket IN ('skip','cancel')),
        'cancelled',count(*) FILTER (WHERE bucket='cancel'),
        'sending',count(*) FILTER (WHERE bucket='sending'),
        'unknown',count(*) FILTER (WHERE bucket='unknown'),
        'busy',count(*) FILTER (WHERE bucket='busy'))
    FROM public.stewardship_family_send_stop_rows_v1($1,$2,$3,$4)
$$;
REVOKE ALL ON FUNCTION public.stewardship_family_send_stop_impact_v1(uuid,uuid,text,bigint)
    FROM PUBLIC;

-- Who may stop a send is who may pause live delivery: the same ordered web
-- owner, live Administrator session and authority as
-- stewardship_delivery_control_guard_v1. Then the send must be the current
-- campaign's current revision of an invitation or reminder, in the current
-- mode and cycle, due or planned ahead, in a campaign that sends in that
-- mode, with no restore review, go-live gate or unreleased work gate, from
-- an unexpired preview, naming exactly the counts the effect applies. A
-- Testing stop names the campaign's current rehearsal (none when there is
-- none), and a Production stop none.
CREATE FUNCTION public.stewardship_family_send_stop_guard_v1()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog, public, pg_temp AS $$
DECLARE campaign public.stewardship_campaign%ROWTYPE;
    runtime public.stewardship_system_configuration%ROWTYPE;
    d public.stewardship_schedule_definition%ROWTYPE;
    instant timestamptz;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'A Family send stop is immutable' USING ERRCODE='23514';
    END IF;
    IF current_setting('transaction_isolation')<>'read committed'
       OR NOT EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
            AND classid=736212 AND objid=1 AND objsubid=2 AND mode='ExclusiveLock' AND granted)
       OR NOT EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
            AND classid=736220 AND objid=1 AND objsubid=2 AND mode='ExclusiveLock' AND granted)
       OR (session_user<>'pk_stewardship_web' AND NOT pg_has_role(session_user,
            (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE')) THEN
        RAISE EXCEPTION 'A Family send stop requires its ordered web owner' USING ERRCODE='42501';
    END IF;
    SELECT * INTO runtime FROM public.stewardship_system_configuration;
    SELECT * INTO campaign FROM public.stewardship_campaign WHERE id=NEW.campaign_id;
    -- A schedule edit locks the definition too, so an edit and a stop of
    -- the same send are ordered.
    SELECT * INTO d FROM public.stewardship_schedule_definition
        WHERE id=NEW.definition_id FOR UPDATE;
    instant:=public.stewardship_campaign_now_v1();
    -- Two refusals the web tells apart by their messages: a sign-in that
    -- ended (the signed-out refusal) and an actor no longer an
    -- Administrator (the closed refusal).
    IF NOT EXISTS(SELECT 1 FROM public.stewardship_portal_session login
            WHERE login.id=NEW.session_id AND login.principal_id=NEW.actor_id
              AND login.revoked_at IS NULL AND login.expires_at>clock_timestamp()
              AND login.last_activity_at>clock_timestamp()-interval '60 minutes'
              AND login.authenticated_at=NEW.authenticated_at
              AND login.authenticated_at<=clock_timestamp()
              AND (NOT EXISTS (SELECT 1 FROM public.stewardship_automation_login command
                       WHERE command.portal_session_id=login.id)
                   OR public.stewardship_automation_fresh_v1(login.id,NEW.actor_id))) THEN
        RAISE EXCEPTION 'A Family send stop requires a live Admin session' USING ERRCODE='42501';
    END IF;
    IF public.stewardship_export_authorized_v1(NEW.actor_id,true) IS NOT TRUE THEN
        RAISE EXCEPTION 'A Family send stop requires an Administrator' USING ERRCODE='42501';
    END IF;
    IF campaign.id IS NULL OR d.id IS NULL
       OR runtime.current_campaign_id IS DISTINCT FROM campaign.id
       OR runtime.mode IS DISTINCT FROM NEW.mode OR runtime.restore_review_required
       OR runtime.version IS DISTINCT FROM NEW.expected_runtime_version
       OR d.campaign_id IS DISTINCT FROM campaign.id OR d.kind NOT IN ('initial','reminder')
       OR d.current_revision_id IS DISTINCT FROM NEW.revision_id
       OR NEW.production_cycle IS DISTINCT FROM
            (CASE WHEN NEW.mode='production' THEN campaign.production_cycle ELSE 0 END)
       OR (NEW.mode='testing' AND campaign.state<>'draft')
       OR (NEW.mode='production' AND campaign.state NOT IN ('scheduled','active','closed'))
       OR NEW.rehearsal_epoch_id IS DISTINCT FROM (CASE WHEN NEW.mode='testing' THEN
            (SELECT k.rehearsal_epoch_id FROM public.stewardship_campaign_credentials k
             WHERE k.campaign_id=campaign.id ORDER BY k.id LIMIT 1) END)
       OR NOT (EXISTS(SELECT 1 FROM public.stewardship_schedule_revision v
                WHERE v.id=NEW.revision_id AND v.due_at<=instant)
            OR EXISTS(SELECT 1 FROM public.stewardship_schedule_occurrence o
                WHERE o.definition_id=NEW.definition_id AND o.revision_id=NEW.revision_id
                  AND o.mode=NEW.mode AND o.production_cycle=NEW.production_cycle))
       OR NEW.preview_at>instant OR NEW.preview_at>=NEW.expires_at OR NEW.expires_at<=instant
       OR NEW.expires_at>NEW.preview_at+interval '5 minutes'
       OR EXISTS(SELECT 1 FROM public.stewardship_campaign_work_gate
            WHERE campaign_id=campaign.id AND state IN ('preparing','running','tombstone'))
       OR EXISTS(SELECT 1 FROM public.stewardship_campaign_credentials
            WHERE campaign_id=campaign.id AND go_live_gate) THEN
        RAISE EXCEPTION 'A Family send stop has stale or blocked inputs' USING ERRCODE='23514';
    END IF;
    -- The counts the effect applies, plus the Families planning had not
    -- reached (read by the caller under these same locks; informational,
    -- and null when the Family population was being refreshed, so that
    -- count could not be known).
    IF coalesce(jsonb_typeof(NEW.impact->'unreached'),'') NOT IN ('number','null')
       OR (CASE WHEN jsonb_typeof(NEW.impact->'unreached')='number'
           THEN (NEW.impact->>'unreached')::numeric<0 ELSE false END)
       OR (NEW.impact - 'unreached') IS DISTINCT FROM public.stewardship_family_send_stop_impact_v1(
            NEW.definition_id,NEW.revision_id,NEW.mode,NEW.production_cycle) THEN
        RAISE EXCEPTION 'The Family send changed; review a new preview' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.stewardship_family_send_stop_guard_v1() FROM PUBLIC;
DROP TRIGGER IF EXISTS family_send_stop_guard ON public.stewardship_family_send_stop;
CREATE TRIGGER family_send_stop_guard BEFORE INSERT OR UPDATE OR DELETE
    ON public.stewardship_family_send_stop FOR EACH ROW
    EXECUTE FUNCTION public.stewardship_family_send_stop_guard_v1();

-- What the stop settles at once, in its own transaction: exactly the rows
-- the guard counted (skip and cancel), as stewardship_schedule_cancel_v1
-- settles a replaced revision. Rows are locked in id order first, as every
-- producer and claim takes them. Running tasks keep their lease and find
-- the skipped occurrence or cancelled email at their next check.
CREATE FUNCTION public.stewardship_family_send_stop_effect_v1()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog, public, pg_temp AS $$
DECLARE occurrences uuid[]; messages uuid[]; roots uuid[];
    skipped bigint; cancelled bigint;
BEGIN
    PERFORM 1 FROM public.stewardship_schedule_occurrence
        WHERE definition_id=NEW.definition_id AND revision_id=NEW.revision_id
          AND mode=NEW.mode AND production_cycle=NEW.production_cycle
        ORDER BY id FOR UPDATE;
    SELECT coalesce(array_agg(r.occurrence_id ORDER BY r.occurrence_id),'{}'),
           coalesce(array_agg(r.outbox_id ORDER BY r.outbox_id)
               FILTER (WHERE r.bucket='cancel'),'{}')
        INTO occurrences,messages
        FROM public.stewardship_family_send_stop_rows_v1(
            NEW.definition_id,NEW.revision_id,NEW.mode,NEW.production_cycle) r
        WHERE r.bucket IN ('skip','cancel');
    -- Their tasks: each email's delivery task, each occurrence's own task
    -- chain, and each occurrence's preparation tickets.
    SELECT coalesce(array_agg(DISTINCT root),'{}') INTO roots FROM (
        SELECT m.task_id AS root FROM public.stewardship_outbox_message m
            WHERE m.id=ANY(messages)
        UNION SELECT t.root_id FROM public.stewardship_schedule_occurrence o
            JOIN public.stewardship_task_run t ON t.id=o.task_id
            WHERE o.id=ANY(occurrences)
        UNION SELECT q.task_id FROM public.stewardship_family_mail_preparation q
            WHERE q.occurrence_id=ANY(occurrences)) chosen;
    PERFORM 1 FROM public.stewardship_outbox_message m WHERE m.id=ANY(messages)
        ORDER BY m.id FOR UPDATE;
    PERFORM 1 FROM public.stewardship_task_run t WHERE t.root_id=ANY(roots)
        ORDER BY t.id FOR UPDATE;
    UPDATE public.stewardship_outbox_message m SET
        state='cancelled',action='cancel_unsent',version=m.version+1,
        actor_id=NEW.actor_id,correlation_id=NEW.correlation_id,command_id=gen_random_uuid(),
        command_digest=encode(sha256(convert_to(jsonb_build_array(
            'family_send_stop',NEW.id,m.id,m.version)::text,'UTF8')),'hex'),
        reason='send_stopped',finished_at=statement_timestamp(),sealed_substitutions=NULL,
        sealed_key_id=NULL,pause_hold_id=NULL
    WHERE m.id=ANY(messages) AND m.state IN ('pending','retry_wait');
    GET DIAGNOSTICS cancelled=ROW_COUNT;
    -- A running occurrence needs the schedule effect proof, as for a
    -- schedule edit; a pending one does not, but the proof is harmless.
    INSERT INTO public.stewardship_schedule_effect
        SELECT pg_current_xact_id(),pg_backend_pid(),o.id,o.version,
            NEW.actor_id,NEW.correlation_id,'send_stopped'
        FROM public.stewardship_schedule_occurrence o
        WHERE o.id=ANY(occurrences) AND o.state IN ('pending','running');
    UPDATE public.stewardship_schedule_occurrence SET
        state='skipped',version=version+1,reason='send_stopped',lease_expires_at=NULL,
        actor_id=NEW.actor_id,correlation_id=NEW.correlation_id
    WHERE id=ANY(occurrences) AND state IN ('pending','running');
    GET DIAGNOSTICS skipped=ROW_COUNT;
    DELETE FROM public.stewardship_schedule_effect
        WHERE transaction_id=pg_current_xact_id() AND backend=pg_backend_pid();
    UPDATE public.stewardship_task_run t SET state='cancelled',action='safe_cancel',
        version=t.version+1,actor_id=NEW.actor_id,correlation_id=NEW.correlation_id,
        lease_expires_at=NULL
    WHERE t.state IN ('queued','retry_wait') AND t.root_id=ANY(roots);
    IF skipped IS DISTINCT FROM (NEW.impact->>'skipped')::bigint
       OR cancelled IS DISTINCT FROM (NEW.impact->>'cancelled')::bigint THEN
        RAISE EXCEPTION 'A Family send stop applied other counts than it recorded'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.stewardship_family_send_stop_effect_v1() FROM PUBLIC;
DROP TRIGGER IF EXISTS family_send_stop_effect ON public.stewardship_family_send_stop;
CREATE TRIGGER family_send_stop_effect AFTER INSERT
    ON public.stewardship_family_send_stop FOR EACH ROW
    EXECUTE FUNCTION public.stewardship_family_send_stop_effect_v1();

-- Whether one send is stopped: the one predicate the resume plan and the
-- occurrence trigger read. A Testing stop is in force only while the
-- rehearsal it was made in is the campaign's current one, so a rehearsal
-- started after a go-live is cancelled or withdrawn may send the same
-- schedule again; a Production stop always is (its send is one cycle's).
-- An invoker with no table dependency, so the plan's view depends on this
-- function and not on the stop table; the fresh-install baseline
-- (delivery_recovery.sql) creates the same text before the view. PUBLIC
-- keeps EXECUTE: a view checks a function's EXECUTE against the login
-- querying it, and every login granted the plan or its summary (web, the
-- inspection login) must be able to call it. As an invoker it reads only
-- what the caller's own grants on the stop and credentials tables allow.
CREATE OR REPLACE FUNCTION public.stewardship_family_send_stopped_v1(
    definition uuid, revision uuid, send_mode text, cycle bigint
) RETURNS boolean LANGUAGE sql STABLE
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT EXISTS(SELECT 1 FROM public.stewardship_family_send_stop s
        WHERE s.definition_id=$1 AND s.revision_id=$2 AND s.mode=$3
          AND s.production_cycle=$4
          AND s.rehearsal_epoch_id IS NOT DISTINCT FROM (CASE WHEN $3='testing' THEN
              (SELECT k.rehearsal_epoch_id FROM public.stewardship_campaign_credentials k
               WHERE k.campaign_id=s.campaign_id ORDER BY k.id LIMIT 1) END))
$$;

-- Beneath every planner: no new occurrence of a stopped send, and no claim
-- of one of its occurrences (a move to running, which preparation and every
-- submission make before writing), from any login. An outcome of an email
-- already being sent moves its occurrence out of running, never into it.
CREATE FUNCTION public.stewardship_family_send_stop_occurrence_v1()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_OP='INSERT' OR (NEW.state='running' AND OLD.state<>'running') THEN
        IF public.stewardship_family_send_stopped_v1(
            NEW.definition_id,NEW.revision_id,NEW.mode,NEW.production_cycle) THEN
            RAISE EXCEPTION 'This Family send was stopped' USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.stewardship_family_send_stop_occurrence_v1() FROM PUBLIC;
DROP TRIGGER IF EXISTS family_send_stop_occurrence ON public.stewardship_schedule_occurrence;
CREATE TRIGGER family_send_stop_occurrence BEFORE INSERT OR UPDATE OF state
    ON public.stewardship_schedule_occurrence FOR EACH ROW
    EXECUTE FUNCTION public.stewardship_family_send_stop_occurrence_v1();

-- The resume plan's grants before the replacement, compared in the DO
-- block. A transaction-local setting holds them: the migration login has
-- no TEMP privilege.
SELECT set_config('stewardship.migration_0208_acl', (
    SELECT string_agg(c.relname||'='||coalesce(c.relacl::text,'default'),';' ORDER BY c.relname)
    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='public' AND c.relname IN ('stewardship_delivery_family_recovery',
        'stewardship_delivery_family_recovery_summary')), true);

CREATE OR REPLACE VIEW public.stewardship_delivery_family_recovery AS
WITH scope AS (
    -- workgroup_duids: the campaign's Reminder WorkGroup members (#861, #866),
    -- read as source.workgroups.excluded_duids reads them (#1305). A cleared
    -- setting stops applying at once; while one is set, the current
    -- snapshot's recorded read applies whichever name it was read for, so a
    -- rename keeps the previous WorkGroup's Families until a refresh reads
    -- the new name.
    SELECT c.id,c.production_cycle,p.ends_at,(
        SELECT s.cursor->'load'->'reminder_workgroup'->'family_duids'
        FROM public.stewardship_source_current sc
        JOIN public.stewardship_source_snapshot s ON s.id=sc.snapshot_id
        WHERE coalesce(p.values->>'reminder_workgroup','')<>''
            AND jsonb_typeof(s.cursor->'load'->'reminder_workgroup'->'name')='string'
            AND jsonb_typeof(s.cursor->'load'->'reminder_workgroup'->'family_duids')='array'
    ) AS workgroup_duids
    FROM public.stewardship_system_configuration r
    JOIN public.stewardship_campaign c ON c.id=r.current_campaign_id
    JOIN public.stewardship_campaign_configuration p ON p.id=c.active_configuration_id
    WHERE r.mode='production' AND c.delivery_paused
), stopped AS (
    -- The campaign's stopped Production sends (#531): current revisions an
    -- Administrator stopped in this Production cycle.
    SELECT d.id AS definition_id,d.kind
    FROM scope s
    JOIN public.stewardship_schedule_definition d ON d.campaign_id=s.id
    WHERE public.stewardship_family_send_stopped_v1(
        d.id,d.current_revision_id,'production',s.production_cycle)
), inputs AS (
    SELECT s.id AS campaign_id,f.id AS family_id,f.version AS family_version,
        f.source_generation,f.active,f.email_eligible,f.email_deliverable,
        f.effective_submission_id,s.ends_at,
        d.id AS definition_id,d.version AS definition_version,d.kind,
        d.current_revision_id AS revision_id,v.due_at,
        o.id AS occurrence_id,o.version AS occurrence_version,
        coalesce(o.state,'pending') AS state,o.outbox_id,
        coalesce(w.blocking,false) AS uncertain,
        w.task_versions,w.outbox_version,
        EXISTS(SELECT 1 FROM public.stewardship_schedule_definition initial
            JOIN public.stewardship_restore_delivery_hold h ON h.definition_id=initial.id
            WHERE initial.campaign_id=s.id AND initial.kind='initial'
                AND h.mode='production' AND h.target='family:'||f.id::text
                AND h.slot='once' AND h.state='unreviewed') AS initial_unreviewed
    FROM scope s
    JOIN public.stewardship_family_campaign f ON f.campaign_id=s.id
    JOIN public.stewardship_schedule_definition d ON d.campaign_id=s.id
        AND d.kind IN ('initial','reminder') AND d.current_revision_id IS NOT NULL
    JOIN public.stewardship_schedule_revision v ON v.id=d.current_revision_id
        AND v.due_at<=public.stewardship_campaign_now_v1()
    LEFT JOIN LATERAL (
        SELECT current.* FROM public.stewardship_schedule_occurrence current
        WHERE current.revision_id=d.current_revision_id AND current.mode='production'
            AND current.target='family:'||f.id::text AND current.slot='once'
            AND current.production_cycle=s.production_cycle
        ORDER BY current.recovery_generation DESC LIMIT 1
    ) o ON true
    LEFT JOIN public.stewardship_schedule_work_row w ON w.id=o.id
    WHERE NOT EXISTS(SELECT 1 FROM public.stewardship_schedule_fulfillment covered
        WHERE covered.definition_id=d.id AND covered.mode='production'
            AND covered.target='family:'||f.id::text AND covered.slot='once')
      AND NOT EXISTS(SELECT 1 FROM public.stewardship_restore_delivery_hold h
        WHERE h.definition_id=d.id AND h.mode='production'
            AND h.target='family:'||f.id::text AND h.slot='once'
            AND h.state IN ('unreviewed','assumed_delivered'))
      AND (o.id IS NOT NULL OR (f.active AND f.email_eligible
          AND f.effective_submission_id IS NULL
          -- A stopped send materializes nothing more (#531).
          AND NOT EXISTS(SELECT 1 FROM stopped WHERE stopped.definition_id=d.id)))
), groups AS (
    SELECT inputs.*,
        bool_or(uncertain OR state='delivery_unknown') OVER family AS group_uncertain,
        bool_or(kind='initial' AND state IN ('failed','skipped','coalesced'))
            OVER family AS initial_unfulfilled,
        -- A stopped send's occurrence is skipped, never selected (#531).
        first_value(definition_id) OVER (
            PARTITION BY family_id ORDER BY
                CASE WHEN state IN ('pending','running') AND NOT EXISTS(
                    SELECT 1 FROM stopped WHERE stopped.definition_id=inputs.definition_id)
                    THEN 0 ELSE 1 END,
                CASE kind WHEN 'initial' THEN 0 ELSE 1 END,
                due_at DESC,definition_id DESC,occurrence_id DESC
        ) AS selected_definition
    FROM inputs
    WINDOW family AS (PARTITION BY family_id)
), reasons AS (
    SELECT groups.*,CASE
        WHEN group_uncertain THEN 'delivery_unresolved'
        -- An Administrator stopped this send (#531): its pending occurrence
        -- is skipped, as planning skips it.
        WHEN EXISTS(SELECT 1 FROM stopped WHERE stopped.definition_id=groups.definition_id)
            THEN 'send_stopped'
        WHEN public.stewardship_campaign_now_v1()>=ends_at THEN 'campaign_closed'
        WHEN NOT active OR NOT email_eligible THEN 'family_ineligible'
        WHEN effective_submission_id IS NOT NULL THEN 'family_responded'
        -- A Reminder WorkGroup Family's reminders are skipped, as planning
        -- skips them (plan_family, same precedence). Only its reminder rows:
        -- its due invitation is still selected, and its reminders no longer
        -- coalesce into it.
        WHEN kind='reminder' AND EXISTS(SELECT 1 FROM scope s
            JOIN public.stewardship_family_campaign wf ON wf.id=groups.family_id
            WHERE s.id=groups.campaign_id
                AND s.workgroup_duids OPERATOR(pg_catalog.@>) jsonb_build_array(wf.family_duid))
            THEN 'workgroup_excluded'
        WHEN NOT email_deliverable THEN 'no_deliverable_recipient'
        WHEN initial_unreviewed OR initial_unfulfilled THEN 'initial_unfulfilled'
        -- A Family whose invitation was stopped before it was delivered
        -- waits, as one whose invitation was skipped (#531).
        WHEN EXISTS(SELECT 1 FROM stopped initial WHERE initial.kind='initial'
                AND NOT EXISTS(SELECT 1 FROM public.stewardship_schedule_fulfillment c
                    WHERE c.definition_id=initial.definition_id AND c.mode='production'
                        AND c.target='family:'||groups.family_id::text AND c.slot='once'
                        AND c.disposition='delivered')
                AND NOT EXISTS(SELECT 1 FROM public.stewardship_restore_delivery_hold h
                    WHERE h.definition_id=initial.definition_id AND h.mode='production'
                        AND h.target='family:'||groups.family_id::text AND h.slot='once'
                        AND h.state='assumed_delivered'))
            THEN 'initial_unfulfilled'
        ELSE '' END AS reason
    FROM groups
) SELECT reasons.*,CASE
    WHEN state NOT IN ('pending','running','delivery_unknown') THEN 'unchanged'
    WHEN reason='delivery_unresolved' THEN 'blocked'
    WHEN reason='initial_unfulfilled' THEN 'deferred'
    WHEN reason<>'' THEN 'skipped'
    WHEN definition_id=selected_definition THEN 'selected'
    ELSE 'coalesced' END AS disposition
FROM reasons;

-- Refuse to commit unless every object above is installed as declared.
DO $check$
DECLARE
    pinned text[] := ARRAY['search_path=pg_catalog, public, pg_temp'];
    definition text := pg_get_viewdef('public.stewardship_delivery_family_recovery'::regclass);
BEGIN
    IF to_regclass('public.stewardship_family_send_stop') IS NULL
       OR NOT EXISTS(SELECT 1 FROM pg_constraint c JOIN pg_index i ON i.indexrelid=c.conindid
            WHERE c.conrelid='public.stewardship_family_send_stop'::regclass
              AND c.conname='family_send_stop_once' AND c.contype='u'
              AND i.indnullsnotdistinct AND i.indnatts=5)
       OR NOT EXISTS(SELECT 1 FROM pg_constraint
            WHERE conrelid='public.stewardship_family_send_stop'::regclass
              AND conname='family_send_stop_epoch' AND contype='c') THEN
        RAISE EXCEPTION 'Migration 0208: the Family send stop table is not installed';
    END IF;
    -- Five definers, each pinning its search_path, none executable by PUBLIC.
    IF (SELECT count(*) FROM pg_proc p
        WHERE p.prosecdef AND p.proconfig=pinned
          AND NOT has_function_privilege('public',p.oid,'EXECUTE')
          AND p.oid IN (
            to_regprocedure('public.stewardship_family_send_stop_rows_v1(uuid,uuid,text,bigint)'),
            to_regprocedure('public.stewardship_family_send_stop_impact_v1(uuid,uuid,text,bigint)'),
            to_regprocedure('public.stewardship_family_send_stop_guard_v1()'),
            to_regprocedure('public.stewardship_family_send_stop_effect_v1()'),
            to_regprocedure('public.stewardship_family_send_stop_occurrence_v1()')))<>5 THEN
        RAISE EXCEPTION 'Migration 0208: a Family send stop function is not installed as declared';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_family_send_stopped_v1(uuid,uuid,text,bigint)')
          AND NOT p.prosecdef AND p.proconfig=pinned
          AND position('rehearsal_epoch_id' IN p.prosrc)>0) THEN
        RAISE EXCEPTION 'Migration 0208: stewardship_family_send_stopped_v1 is not installed as declared';
    END IF;
    -- The three triggers are attached to their functions, row by row, on
    -- their events (tgtype bits: 1 row, 2 before, 4 insert, 8 delete,
    -- 16 update): the guard before every insert, update and delete of a
    -- stop, the effect after its insert, and the occurrence check before
    -- each insert and each update of an occurrence's state column only.
    IF (SELECT count(*) FROM pg_trigger t
        WHERE NOT t.tgisinternal AND t.tgenabled='O' AND (
            (t.tgrelid='public.stewardship_family_send_stop'::regclass
                AND t.tgname='family_send_stop_guard'
                AND t.tgfoid='public.stewardship_family_send_stop_guard_v1()'::regprocedure
                AND t.tgtype=31 AND t.tgattr::text='')
            OR (t.tgrelid='public.stewardship_family_send_stop'::regclass
                AND t.tgname='family_send_stop_effect'
                AND t.tgfoid='public.stewardship_family_send_stop_effect_v1()'::regprocedure
                AND t.tgtype=5 AND t.tgattr::text='')
            OR (t.tgrelid='public.stewardship_schedule_occurrence'::regclass
                AND t.tgname='family_send_stop_occurrence'
                AND t.tgfoid='public.stewardship_family_send_stop_occurrence_v1()'::regprocedure
                AND t.tgtype=23 AND t.tgattr::text=(SELECT a.attnum::text FROM pg_attribute a
                    WHERE a.attrelid='public.stewardship_schedule_occurrence'::regclass
                      AND a.attname='state'))))<>3 THEN
        RAISE EXCEPTION 'Migration 0208: a Family send stop trigger is not attached';
    END IF;
    -- The resume plan reads the stops, still reads the WorkGroup, and the
    -- summary and recovery function still read it, with unchanged grants.
    IF position('send_stopped' IN definition)=0
        OR position('stewardship_family_send_stopped_v1' IN definition)=0
        OR position('workgroup_excluded' IN definition)=0 THEN
        RAISE EXCEPTION 'Migration 0208: stewardship_delivery_family_recovery was not replaced';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_depend d JOIN pg_rewrite r ON r.oid=d.objid
        WHERE r.ev_class='public.stewardship_delivery_family_recovery_summary'::regclass
            AND d.refobjid='public.stewardship_delivery_family_recovery'::regclass) THEN
        RAISE EXCEPTION 'Migration 0208: the recovery summary no longer reads the plan';
    END IF;
    IF NOT (SELECT prosecdef FROM pg_proc
        WHERE oid='public.stewardship_delivery_recover_families_v1(uuid)'::regprocedure) THEN
        RAISE EXCEPTION 'Migration 0208: stewardship_delivery_recover_families_v1 lost SECURITY DEFINER';
    END IF;
    IF current_setting('stewardship.migration_0208_acl', true) IS DISTINCT FROM (
        SELECT string_agg(c.relname||'='||coalesce(c.relacl::text,'default'),';' ORDER BY c.relname)
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname IN ('stewardship_delivery_family_recovery',
            'stewardship_delivery_family_recovery_summary')) THEN
        RAISE EXCEPTION 'Migration 0208: the Family recovery views lost or changed their grants';
    END IF;
END
$check$;
