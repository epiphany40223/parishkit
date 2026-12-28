-- Frozen forward migration file 0292 (the repository-wide file sequence): the site
-- keeps working when the server's clock was set back (#4106).
--
-- This file is installed by its Django migration in the accounts app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- Six row guards compare a new time with one stored before the step, and refused
-- every write until the clock had caught up. Each is replaced whole. The new rule
-- applies only while the clock reads earlier than the stored time, which it never
-- does otherwise, so every other write is judged as before:
--
-- - stewardship_family_baseline_guard_v1 (from 0231): a form ends when it began.
-- - stewardship_portal_user_mutable_v1 (from 0206): a verification stamped in this
--   very transaction may replace a later one.
-- - stewardship_family_engagement_guard_v1 (from 0002): a later time may stay.
-- - stewardship_task_state_v1 (from the baseline): a task older than the step
--   renews its lease.
-- - stewardship_source_lease_owner_guard (from the baseline): the source lease's
--   times may move back by the step, all together.
-- - stewardship_source_snapshot_guard (from 0009): a refresh is completed when it
--   began and promoted when it was completed.
--
-- The previous release works beside this: it writes what it wrote before. CREATE OR
-- REPLACE keeps each function's owner and grants; the closing DO block compares them.
--
-- No table, row, constraint, trigger or grant changes, and no table is locked.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' grants, settings, owner and rights, compared in the
-- DO block. A transaction-local setting holds them: the migration login has no
-- TEMP privilege.
SELECT set_config('stewardship.migration_0292_acl', (
    SELECT string_agg(p.proname||'/'||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text, ',' ORDER BY p.proname)
    FROM pg_proc p
    WHERE p.pronamespace='public'::regnamespace AND p.proname IN (
        'stewardship_family_baseline_guard_v1',
        'stewardship_family_engagement_guard_v1',
        'stewardship_portal_user_mutable_v1',
        'stewardship_source_lease_owner_guard',
        'stewardship_source_snapshot_guard',
        'stewardship_task_state_v1')), true);

CREATE OR REPLACE FUNCTION public.stewardship_family_baseline_guard_v1() RETURNS trigger
    LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    session_row public.stewardship_family_session;
    runtime_row public.stewardship_system_configuration;
    family_row public.stewardship_family_campaign;
    campaign_row public.stewardship_campaign;
    campaign_config public.stewardship_campaign_configuration;
    credential_row public.stewardship_campaign_credentials;
    instant timestamptz := clock_timestamp();
    previous_id uuid;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
          AND classid=736220 AND objid=1 AND objsubid=2
          AND mode='ExclusiveLock' AND granted
    ) THEN
        RAISE EXCEPTION 'Form metadata requires ordered admission' USING ERRCODE='23514';
    END IF;
    IF TG_OP = 'DELETE' THEN
        IF public.stewardship_test_response_cleanup_v1(OLD.mode,OLD.rehearsal_epoch_id) THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION 'Form metadata deletion requires its retention owner' USING ERRCODE='23514';
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF OLD.state <> 'open' OR NEW.state = 'open'
           OR NEW.version <> OLD.version + 1
           OR (to_jsonb(NEW) - ARRAY['state','ended_at','version','updated_at'])
                IS DISTINCT FROM
              (to_jsonb(OLD) - ARRAY['state','ended_at','version','updated_at'])
           OR NEW.ended_at > instant THEN
            RAISE EXCEPTION 'Form metadata bindings are immutable' USING ERRCODE='23514';
        END IF;
        IF NEW.state = 'expired' AND NEW.expires_at > instant THEN
            RAISE EXCEPTION 'The form has not expired' USING ERRCODE='23514';
        END IF;
        -- The clock was set back since the form was opened (#4106): it ends
        -- when it began, never before.
        IF instant < OLD.created_at AND NEW.ended_at < OLD.created_at THEN
            NEW.ended_at := OLD.created_at;
        END IF;
        NEW.updated_at := instant;
        RETURN NEW;
    END IF;
    SELECT * INTO runtime_row FROM public.stewardship_system_configuration FOR UPDATE;
    SELECT * INTO session_row FROM public.stewardship_family_session
        WHERE id=NEW.family_session_id FOR UPDATE;
    IF NOT FOUND OR session_row.family_id <> NEW.family_id
       OR session_row.revoked_at IS NOT NULL
       OR instant >= session_row.expires_at
       OR instant >= session_row.last_activity_at + interval '60 minutes'
       OR session_row.mode <> runtime_row.mode
       OR session_row.rehearsal_epoch_id IS DISTINCT FROM NEW.rehearsal_epoch_id
       OR NEW.mode <> (CASE session_row.mode WHEN 'testing' THEN 'test' ELSE 'live' END)
       OR NEW.expires_at > session_row.expires_at
       OR NEW.expires_at <= instant OR NEW.state <> 'open'
       OR NEW.version <> 1 OR NEW.actor_id IS DISTINCT FROM NEW.family_id
       OR NEW.configuration_id IS DISTINCT FROM runtime_row.active_configuration_id
       OR runtime_row.restore_review_required
       OR session_row.credential_epoch IS DISTINCT FROM
           (SELECT family_link_epoch FROM public.stewardship_credential_deployment)
    THEN
        RAISE EXCEPTION 'Form session admission is unavailable' USING ERRCODE='23514';
    END IF;
    SELECT * INTO family_row FROM public.stewardship_family_campaign
        WHERE id=NEW.family_id FOR UPDATE;
    SELECT * INTO campaign_row FROM public.stewardship_campaign
        WHERE id=family_row.campaign_id;
    SELECT * INTO campaign_config FROM public.stewardship_campaign_configuration
        WHERE id=campaign_row.active_configuration_id;
    SELECT * INTO credential_row FROM public.stewardship_campaign_credentials
        WHERE campaign_id=campaign_row.id;
    IF family_row.id IS NULL OR NOT family_row.portal_eligible
       OR campaign_row.id IS DISTINCT FROM runtime_row.current_campaign_id
       OR campaign_config.id IS NULL OR credential_row.id IS NULL
       OR credential_row.go_live_gate OR credential_row.population_dirty
       -- A live session Staff opened through Open form (assisted_by_id,
       -- which only stewardship_family_assisted_login_v1 sets) may also
       -- open the form after the campaign ends or closes (#2294); a
       -- Family's own session may not. A Testing draft's form opens
       -- before its start too (#3143).
       OR NOT ((NEW.mode='test' OR campaign_config.starts_at <= public.stewardship_campaign_now_v1())
               AND (public.stewardship_campaign_now_v1() < campaign_config.ends_at
                    OR (NEW.mode='live' AND session_row.assisted_by_id IS NOT NULL)))
       OR (NEW.mode='live' AND campaign_row.state NOT IN ('scheduled','active')
           AND (session_row.assisted_by_id IS NULL OR campaign_row.state<>'closed'))
       OR (NEW.mode='test' AND (campaign_row.state <> 'draft'
           OR credential_row.rehearsal_epoch_id IS DISTINCT FROM NEW.rehearsal_epoch_id
           OR NOT EXISTS (SELECT 1 FROM public.stewardship_rehearsal_epoch
                          WHERE id=NEW.rehearsal_epoch_id AND state='active')))
       OR NOT EXISTS (
           SELECT 1 FROM public.stewardship_source_current current_source
             JOIN public.stewardship_source_snapshot snapshot ON snapshot.id=current_source.snapshot_id
           WHERE snapshot.id=NEW.source_id AND snapshot.state='promoted'
             AND snapshot.compacted_at IS NULL
       )
    THEN
        RAISE EXCEPTION 'Form campaign or source admission is unavailable' USING ERRCODE='23514';
    END IF;
    SELECT id INTO previous_id FROM public.stewardship_submission
        WHERE family_id=NEW.family_id AND mode=NEW.mode
          AND rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
        ORDER BY family_version DESC LIMIT 1;
    IF previous_id IS DISTINCT FROM NEW.prior_submission_id THEN
        RAISE EXCEPTION 'The effective Family response changed' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.stewardship_family_engagement_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    IF current_user<>'pk_stewardship_web' AND NOT pg_has_role(current_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE') THEN
        RAISE EXCEPTION 'Only the Family web login records engagement' USING ERRCODE='23514';
    END IF;
    -- After the clock was set back, a stored later time may stay (#4106).
    IF NEW.last_seen_at>clock_timestamp()
       AND (TG_OP='INSERT' OR NEW.last_seen_at IS DISTINCT FROM OLD.last_seen_at) THEN
        RAISE EXCEPTION 'Engagement cannot be recorded in the future' USING ERRCODE='23514';
    END IF;
    -- A Testing row belongs to a rehearsal epoch of the Family's own campaign,
    -- so Production-transition cleanup selects it exactly (production.sql).
    IF NEW.mode='test' AND NOT EXISTS (SELECT 1 FROM public.stewardship_rehearsal_epoch e
        JOIN public.stewardship_family_campaign f ON f.campaign_id=e.campaign_id
        WHERE e.id=NEW.rehearsal_epoch_id AND f.id=NEW.family_id) THEN
        RAISE EXCEPTION 'Testing engagement requires its campaign rehearsal epoch' USING ERRCODE='23514';
    END IF;
    IF TG_OP='INSERT' THEN
        IF NEW.version<>1 THEN
            RAISE EXCEPTION 'A new engagement record starts at version 1' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    IF (OLD.first_link_at IS NOT NULL AND (NEW.first_link_at IS NULL OR NEW.first_link_at>OLD.first_link_at))
       OR (OLD.first_form_at IS NOT NULL AND (NEW.first_form_at IS NULL OR NEW.first_form_at>OLD.first_form_at))
       OR (OLD.first_progress_at IS NOT NULL AND (NEW.first_progress_at IS NULL OR NEW.first_progress_at>OLD.first_progress_at))
       OR public.stewardship_engagement_rank_v1(NEW.furthest_section)<public.stewardship_engagement_rank_v1(OLD.furthest_section)
       OR (public.stewardship_engagement_rank_v1(NEW.furthest_section)=public.stewardship_engagement_rank_v1(OLD.furthest_section)
           AND NEW.furthest_at IS DISTINCT FROM OLD.furthest_at)
       OR NEW.last_seen_at<OLD.last_seen_at THEN
        RAISE EXCEPTION 'Family engagement only moves forward' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_portal_user_mutable_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
            BEGIN
                IF NEW."id" IS DISTINCT FROM OLD."id" OR NEW."created_at" IS DISTINCT FROM OLD."created_at" OR NEW."google_subject" IS DISTINCT FROM OLD."google_subject" THEN
                    RAISE EXCEPTION 'Record identity and bindings are immutable'
                        USING ERRCODE = '23514';
                END IF;
                -- #306 M2: disabling is one-way. No path re-enables an
                -- account; a future Administrator path needs its own evidence.
                IF OLD."disabled" AND NOT NEW."disabled" THEN
                    RAISE EXCEPTION 'A disabled portal user cannot be re-enabled'
                        USING ERRCODE = '23514';
                END IF;
                -- #306 M2: the email and hosted-domain claims change only with
                -- a re-verification stamped in this same transaction, as the
                -- Google sign-in callback does; verified_at only advances,
                -- unless the clock was set back to before it (#4106).
                IF (NEW."email", NEW."hosted_domain", NEW."verified_at")
                   IS DISTINCT FROM (OLD."email", OLD."hosted_domain", OLD."verified_at")
                   AND ((NEW."verified_at" <= OLD."verified_at"
                         AND OLD."verified_at" <= statement_timestamp())
                        OR NEW."verified_at" < transaction_timestamp()
                        OR NEW."verified_at" > statement_timestamp()) THEN
                    RAISE EXCEPTION 'Identity claims change only with a fresh verification'
                        USING ERRCODE = '23514';
                END IF;
                IF NEW.version IS DISTINCT FROM OLD.version + 1 THEN
                    RAISE EXCEPTION 'Every update must advance the record version'
                        USING ERRCODE = '23514';
                END IF;
                NEW.updated_at := statement_timestamp();
                RETURN NEW;
            END;
            $$;

CREATE OR REPLACE FUNCTION public.stewardship_source_lease_owner_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE instant timestamptz := clock_timestamp();
        back interval;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Source ownership cannot be deleted' USING ERRCODE='23514';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.owner_id IS NOT NULL OR NEW.fence <> 0 OR NEW.task_fence <> 0
           OR NEW.external_deadline IS NOT NULL OR NEW.acquired_at IS NOT NULL
           OR NEW.heartbeat_at IS NOT NULL THEN
            RAISE EXCEPTION 'Source ownership must start idle' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    -- The clock was set back since this row was last written (#4106). Its times
    -- may move back by that step, all together and with nothing else: each wait
    -- is then as long as it was at that write, never shorter.
    IF OLD.updated_at > instant THEN
        back := OLD.updated_at - statement_timestamp();
        IF (NEW.acquired_at, NEW.heartbeat_at, NEW.expires_at, NEW.external_deadline)
               IS NOT DISTINCT FROM
           (OLD.acquired_at - back, OLD.heartbeat_at - back, OLD.expires_at - back,
            OLD.external_deadline - back)
           AND (to_jsonb(NEW) - ARRAY['version','updated_at','acquired_at',
                    'heartbeat_at','expires_at','external_deadline'])
               IS NOT DISTINCT FROM
               (to_jsonb(OLD) - ARRAY['version','updated_at','acquired_at',
                    'heartbeat_at','expires_at','external_deadline']) THEN
            RETURN NEW;
        END IF;
    END IF;
    IF NEW.fence = OLD.fence + 1 AND NEW.owner_id IS NOT NULL THEN
        IF OLD.expires_at > instant OR OLD.external_deadline > instant
           OR NEW.acquired_at < COALESCE(OLD.acquired_at, NEW.acquired_at)
           OR NEW.heartbeat_at <> NEW.acquired_at
           OR NEW.external_deadline IS NOT NULL THEN
            RAISE EXCEPTION 'Source takeover is not safe' USING ERRCODE='23514';
        END IF;
    ELSIF NEW.fence = OLD.fence AND OLD.owner_id IS NOT NULL THEN
        IF OLD.expires_at <= instant
           OR NEW.task_fence <> OLD.task_fence
           OR NEW.acquired_at IS DISTINCT FROM OLD.acquired_at
           OR NEW.heartbeat_at IS NULL OR NEW.heartbeat_at < OLD.heartbeat_at
           OR (OLD.external_deadline IS NOT NULL AND
               (NEW.external_deadline IS NULL OR
                NEW.external_deadline < OLD.external_deadline))
           OR (NEW.owner_id IS NOT NULL AND (
               NEW.owner_id <> OLD.owner_id OR NEW.worker_id <> OLD.worker_id
               OR NEW.phase <> OLD.phase OR NEW.expires_at < OLD.expires_at)) THEN
            RAISE EXCEPTION 'Source fence is no longer current' USING ERRCODE='23514';
        END IF;
    ELSE
        RAISE EXCEPTION 'Source fence transition is invalid' USING ERRCODE='23514';
    END IF;
    IF NEW.owner_id IS NOT NULL THEN
        IF NEW.heartbeat_at > instant OR NEW.expires_at <= instant
           OR NOT EXISTS (
            SELECT 1 FROM stewardship_task_run t WHERE t.id=NEW.owner_id
              AND t.state='running' AND t.worker_id=NEW.worker_id
              AND t.fence=NEW.task_fence AND t.lease_expires_at > instant
           ) THEN
            RAISE EXCEPTION 'Source owner requires a live task' USING ERRCODE='23514';
        END IF;
    ELSIF NOT EXISTS (
        SELECT 1 FROM stewardship_task_run t WHERE t.id=OLD.owner_id
          AND t.state='running' AND t.worker_id=OLD.worker_id
          AND t.fence=OLD.task_fence AND t.lease_expires_at > instant
    ) THEN
        RAISE EXCEPTION 'Only a live source owner may release' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.stewardship_source_snapshot_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE current_source stewardship_source_current%ROWTYPE;
        base stewardship_source_snapshot%ROWTYPE;
        evidence jsonb;
        instant timestamptz := clock_timestamp();
BEGIN
    IF TG_OP='DELETE' THEN
        RAISE EXCEPTION 'Source manifests are permanent' USING ERRCODE='23514';
    END IF;
    IF TG_OP='INSERT' THEN
        IF NEW.state <> 'staging' OR NEW.completed_at IS NOT NULL
           OR NEW.content_digest <> '' OR NEW.compacted_at IS NOT NULL THEN
            RAISE EXCEPTION 'Source snapshots must begin in staging'
                USING ERRCODE='23514';
        END IF;
    ELSIF OLD.state='promoted' THEN
        IF (to_jsonb(NEW)-ARRAY['version','updated_at','actor_id','correlation_id',
                'compacted_at']) IS DISTINCT FROM
           (to_jsonb(OLD)-ARRAY['version','updated_at','actor_id','correlation_id',
                'compacted_at']) OR OLD.compacted_at IS NOT NULL
           OR NEW.compacted_at IS NULL THEN
            RAISE EXCEPTION 'Promoted source manifests are immutable'
                USING ERRCODE='23514';
        END IF;
        IF EXISTS (SELECT 1 FROM stewardship_source_current WHERE snapshot_id=OLD.id)
           OR EXISTS (SELECT 1 FROM stewardship_source_pin WHERE snapshot_id=OLD.id
                AND (expires_at IS NULL OR expires_at > clock_timestamp()))
           OR NOT EXISTS (SELECT 1 FROM stewardship_source_lease l
                JOIN stewardship_task_run t ON t.id=l.owner_id
                WHERE l.phase='compaction' AND l.expires_at > clock_timestamp()
                  AND t.state='running' AND t.fence=l.task_fence
                  AND t.worker_id=l.worker_id
                  AND t.lease_expires_at > clock_timestamp())
        THEN
            RAISE EXCEPTION 'Source snapshot is protected from compaction'
                USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    ELSIF NOT ((OLD.state='staging'
            AND NEW.state IN ('staging','ready','rejected','unchanged'))
        OR (OLD.state='ready' AND NEW.state IN ('promoted','rejected'))) THEN
        RAISE EXCEPTION 'Source snapshot transition is invalid' USING ERRCODE='23514';
    END IF;
    IF TG_OP='UPDATE' AND OLD.state='ready' AND (
        NEW.counts IS DISTINCT FROM OLD.counts
        OR NEW.content_digest IS DISTINCT FROM OLD.content_digest
        OR NEW.cursor IS DISTINCT FROM OLD.cursor
        OR NEW.validation IS DISTINCT FROM OLD.validation
    ) THEN
        RAISE EXCEPTION 'Validated source evidence is immutable' USING ERRCODE='23514';
    END IF;

    IF TG_OP='UPDATE' AND NEW.state='rejected' THEN
        IF (to_jsonb(NEW)-ARRAY[
                'version','updated_at','actor_id','correlation_id','state'])
           IS DISTINCT FROM
           (to_jsonb(OLD)-ARRAY['version','updated_at','actor_id','correlation_id','state'])
           OR NOT EXISTS (
            SELECT 1 FROM stewardship_source_lease l
            JOIN stewardship_task_run t ON t.id=l.owner_id
            WHERE l.phase IN ('full','delta') AND l.fence >= OLD.source_fence
              AND l.expires_at > clock_timestamp() AND t.state='running'
              AND t.fence=l.task_fence AND t.worker_id=l.worker_id
              AND t.lease_expires_at > clock_timestamp()
              AND NEW.actor_id=l.worker_id
              AND (l.fence > OLD.source_fence OR (
                   l.owner_id=OLD.task_id AND l.phase=OLD.kind))
           ) THEN
            RAISE EXCEPTION 'Source rejection requires unchanged evidence/live owner'
                USING ERRCODE='23514';
        END IF;
        -- A newer source fence is possible only after prior external drainage.
        -- Keep the old task/fence binding; never rebind its payloads to recovery.
        RETURN NEW;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM stewardship_source_lease l
        JOIN stewardship_task_run t ON t.id=l.owner_id
        WHERE l.owner_id=NEW.task_id AND l.fence=NEW.source_fence AND l.phase=NEW.kind
          AND l.expires_at > clock_timestamp() AND t.state='running'
          AND t.fence=l.task_fence AND t.worker_id=l.worker_id
          AND t.lease_expires_at > clock_timestamp()) THEN
        RAISE EXCEPTION 'Source snapshot requires its live fenced owner'
            USING ERRCODE='23514';
    END IF;
    -- The clock was set back since the refresh began (#4106): it is completed
    -- when it began, and promoted when it was completed, never before.
    IF TG_OP='UPDATE' AND OLD.completed_at IS NULL AND instant < NEW.started_at
       AND NEW.completed_at < NEW.started_at THEN
        NEW.completed_at := NEW.started_at;
    END IF;
    IF TG_OP='UPDATE' AND OLD.promoted_at IS NULL AND instant < NEW.completed_at
       AND NEW.promoted_at < NEW.completed_at THEN
        NEW.promoted_at := NEW.completed_at;
    END IF;
    IF NEW.state IN ('ready','promoted') AND (
        NEW.completed_at IS NULL OR NEW.completed_at < NEW.started_at
        OR NEW.completed_at > greatest(clock_timestamp(), NEW.started_at)
        OR NEW.content_digest=''
        OR NEW.validation->>'schema' IS DISTINCT FROM 'source-corpus-v1'
        OR NEW.validation->'complete' IS DISTINCT FROM 'true'::jsonb
    ) THEN
        RAISE EXCEPTION 'Source snapshot is not validated' USING ERRCODE='23514';
    END IF;
    IF NEW.state='promoted' THEN
        SELECT * INTO current_source FROM stewardship_source_current
            WHERE singleton FOR UPDATE;
        IF NOT FOUND OR NEW.generation <> current_source.generation+1
           OR NEW.base_id IS DISTINCT FROM current_source.snapshot_id
           OR (current_source.organization_id IS NOT NULL AND
               NEW.organization_id <> current_source.organization_id)
           OR NEW.promoted_at < NEW.completed_at
           OR NEW.promoted_at > greatest(clock_timestamp(), NEW.completed_at)
        THEN
            RAISE EXCEPTION 'Source promotion has a stale or inconsistent base'
                USING ERRCODE='23514';
        END IF;
    END IF;
    IF NEW.state='ready' THEN
        evidence := stewardship_source_corpus_evidence(NEW.id);
        IF NEW.counts IS DISTINCT FROM evidence->'counts'
           OR NEW.content_digest IS DISTINCT FROM evidence->>'digest' THEN
            RAISE EXCEPTION 'Source evidence differs from its complete corpus'
                USING ERRCODE='23514';
        END IF;
    END IF;
    -- A quick update whose corpus equals the current one (#630) ends here
    -- instead of staging a copy and promoting it: no membership rows, the
    -- current snapshot's counts and digest, and a terminal state that no
    -- later update may leave. It never becomes source truth.
    IF NEW.state='unchanged' THEN
        -- Hold the pointer still until commit, as promotion's FOR UPDATE
        -- does, so a concurrent promotion cannot make this base stale.
        SELECT * INTO current_source FROM stewardship_source_current
            WHERE singleton FOR SHARE;
        SELECT * INTO base FROM stewardship_source_snapshot WHERE id=NEW.base_id;
        evidence := stewardship_source_corpus_evidence(NEW.id);
        IF NEW.kind <> 'delta' OR base.id IS NULL OR base.state <> 'promoted'
           OR NEW.base_id IS DISTINCT FROM current_source.snapshot_id
           OR NEW.organization_id IS DISTINCT FROM base.organization_id
           OR NEW.completed_at IS NULL OR NEW.completed_at < NEW.started_at
           OR NEW.completed_at > greatest(clock_timestamp(), NEW.started_at)
           OR NEW.validation IS DISTINCT FROM
              '{"schema":"source-unchanged-v1"}'::jsonb
           OR NEW.counts IS DISTINCT FROM base.counts
           OR NEW.content_digest IS DISTINCT FROM base.content_digest
           OR EXISTS (SELECT 1 FROM jsonb_each_text(evidence->'counts') c
                      WHERE c.value <> '0') THEN
            RAISE EXCEPTION 'An unchanged quick update must match the current corpus'
                USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.stewardship_task_state_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $_$
    DECLARE
        root_record public.stewardship_task_run%ROWTYPE;
        previous public.stewardship_task_run%ROWTYPE;
        instant timestamptz := statement_timestamp();
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'Task history cannot be deleted' USING ERRCODE = '23514';
        END IF;
        IF TG_OP = 'INSERT' THEN
            NEW.created_at := instant;
            NEW.updated_at := instant;
            IF NEW.version <> 1 OR NEW.state <> 'queued' OR NEW.attempt <> 0
               OR NEW.fence <> 0 OR NEW.worker_id IS NOT NULL
               OR NEW.heartbeat_at IS NOT NULL OR NEW.lease_expires_at IS NOT NULL
               OR NEW.progress_current <> 0 OR NEW.progress_total <> 0
               OR NEW.actor_id IS DISTINCT FROM NEW.initiated_by_id THEN
                RAISE EXCEPTION 'Invalid initial task state' USING ERRCODE = '23514';
            END IF;
            IF NEW.retry_sequence = 0 THEN
                IF NEW.root_id IS DISTINCT FROM NEW.id OR NEW.parent_id IS NOT NULL
                   OR NEW.retry_command_id IS NOT NULL OR NEW.action <> 'created'
                   OR (NEW.idempotency_key IS NOT NULL AND NEW.idempotency_key !~
                       '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
                THEN
                    RAISE EXCEPTION 'Invalid task root identity'
                        USING ERRCODE = '23514';
                END IF;
            ELSE
                SELECT * INTO root_record FROM public.stewardship_task_run
                WHERE id = NEW.root_id FOR UPDATE;
                SELECT * INTO previous FROM public.stewardship_task_run
                WHERE root_id = NEW.root_id ORDER BY retry_sequence DESC LIMIT 1;
                IF root_record.id IS NULL OR root_record.retry_sequence <> 0
                   OR previous.state <> 'failed'
                   OR NEW.parent_id IS DISTINCT FROM previous.id
                   OR NEW.retry_sequence <> previous.retry_sequence + 1
                   OR NEW.task_type IS DISTINCT FROM root_record.task_type
                   OR NEW.domain_request_id IS DISTINCT FROM
                      root_record.domain_request_id
                   OR NEW.initiated_by_id IS NULL OR NEW.retry_command_id IS NULL
                   OR NEW.action <> 'explicit_retry'
                   OR NEW.idempotency_key IS DISTINCT FROM
                       'retry:' || NEW.root_id::text || ':' || NEW.retry_sequence::text
                THEN
                    RAISE EXCEPTION 'Invalid explicit task retry'
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END IF;

        IF OLD.state IN ('succeeded', 'failed', 'cancelled') THEN
            RAISE EXCEPTION 'Terminal tasks cannot be reopened' USING ERRCODE = '23514';
        END IF;
        -- Every action names its precise permitted edge. Codes carry no raw
        -- provider errors, arguments, output text or private values.
        IF NOT (
            (NEW.action = 'claim' AND OLD.state IN ('queued', 'retry_wait')
                AND NEW.state = 'running' AND OLD.not_before <= instant)
            OR (OLD.state = 'running' AND (
                (NEW.action IN ('heartbeat', 'progress') AND NEW.state = 'running')
                OR (NEW.action = 'complete' AND NEW.state = 'succeeded')
                OR (NEW.action = 'retryable_failure' AND NEW.state = 'retry_wait')
                OR (NEW.action = 'permanent_failure' AND NEW.state = 'failed')
                OR (NEW.action = 'lease_expired' AND NEW.state = 'abandoned'
                    AND OLD.lease_expires_at <= instant)))
            OR (NEW.action = 'safe_cancel' AND NEW.state = 'cancelled'
                AND OLD.state IN ('queued', 'running', 'retry_wait'))
            OR (OLD.state = 'abandoned' AND (
                (NEW.action = 'recovery_retry' AND NEW.state = 'retry_wait')
                OR (NEW.action = 'recovery_complete' AND NEW.state = 'succeeded')
                OR (NEW.action = 'recovery_fail' AND NEW.state = 'failed')
                OR (NEW.action = 'recovery_cancel' AND NEW.state = 'cancelled')))
        ) THEN
            RAISE EXCEPTION 'Invalid task transition or timing' USING ERRCODE = '23514';
        END IF;
        IF NEW.action = 'claim' THEN
            IF NEW.worker_id IS NULL OR NEW.actor_id IS DISTINCT FROM NEW.worker_id
               OR NEW.fence <> OLD.fence + 1 OR NEW.attempt <> OLD.attempt + 1 THEN
                RAISE EXCEPTION 'Invalid task claim' USING ERRCODE = '23514';
            END IF;
        ELSE
            IF NEW.worker_id IS DISTINCT FROM OLD.worker_id
               OR NEW.attempt <> OLD.attempt
               OR NEW.fence <> OLD.fence + (CASE WHEN NEW.action = 'lease_expired'
                                               THEN 1 ELSE 0 END) THEN
                RAISE EXCEPTION 'Invalid task claim binding' USING ERRCODE = '23514';
            END IF;
        END IF;
        IF OLD.state = 'running' AND NEW.action <> 'lease_expired'
           AND (OLD.lease_expires_at <= instant
                OR NEW.actor_id IS DISTINCT FROM OLD.worker_id) THEN
            RAISE EXCEPTION 'Task lease is expired or not owned'
                USING ERRCODE = '23514';
        END IF;
        IF NEW.action = 'lease_expired' AND NEW.actor_id IS NOT NULL THEN
            RAISE EXCEPTION 'Lease expiry has no worker actor' USING ERRCODE = '23514';
        END IF;
        IF NEW.action IN ('claim', 'heartbeat') THEN
            IF NEW.heartbeat_at IS NULL OR NEW.heartbeat_at > instant
               -- Unless the clock was set back to before the task (#4106).
               OR (NEW.heartbeat_at < NEW.created_at AND instant >= NEW.created_at)
               OR NEW.lease_expires_at IS NULL OR NEW.lease_expires_at <= instant
               OR NEW.lease_expires_at > instant + interval '300 seconds' THEN
                RAISE EXCEPTION 'Invalid task lease interval' USING ERRCODE = '23514';
            END IF;
            NEW.heartbeat_at := instant;
        ELSIF NEW.heartbeat_at IS DISTINCT FROM OLD.heartbeat_at
              OR (NEW.state = 'running'
                  AND NEW.lease_expires_at IS DISTINCT FROM OLD.lease_expires_at)
              OR (NEW.state <> 'running' AND NEW.lease_expires_at IS NOT NULL) THEN
            RAISE EXCEPTION 'Task lease fields require claim or heartbeat'
                USING ERRCODE = '23514';
        END IF;
        IF NEW.action IN ('retryable_failure', 'recovery_retry') THEN
            IF NEW.not_before <= instant
               OR NEW.not_before > instant + interval '86400 seconds' THEN
                RAISE EXCEPTION 'Invalid task retry time' USING ERRCODE = '23514';
            END IF;
        ELSIF NEW.not_before IS DISTINCT FROM OLD.not_before THEN
            RAISE EXCEPTION 'Task retry time is bound to retry transitions'
                USING ERRCODE = '23514';
        END IF;
        IF NEW.action = 'claim' THEN
            IF NEW.progress_current <> 0 OR NEW.progress_total <> 0 THEN
                RAISE EXCEPTION 'Task claims must reset attempt progress'
                    USING ERRCODE = '23514';
            END IF;
        ELSIF NEW.action = 'progress' THEN
            IF NEW.progress_current < OLD.progress_current
               OR NEW.progress_total < OLD.progress_total THEN
                RAISE EXCEPTION 'Task progress cannot move backwards'
                    USING ERRCODE = '23514';
            END IF;
        ELSIF NEW.progress_current <> OLD.progress_current
              OR NEW.progress_total <> OLD.progress_total THEN
            RAISE EXCEPTION 'Task progress requires its own action'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END;
    $_$;

-- Refuse to commit unless exactly these functions are installed, with the owner,
-- grants and settings they had, and a trigger still calls each. It reads only the
-- catalog.
DO $check$
BEGIN
    IF EXISTS (
        SELECT 1 FROM (VALUES
            ('stewardship_family_baseline_guard_v1',
             'ddd087bc430df15a3654dfc41f5e5004'),
            ('stewardship_family_engagement_guard_v1',
             '04c4f386596ca8883843c9565caf2ca0'),
            ('stewardship_portal_user_mutable_v1',
             '857b1d58194b1b93aaab79bf041a0e19'),
            ('stewardship_source_lease_owner_guard',
             '9d81bd143f67b53effcd6474bf930e67'),
            ('stewardship_source_snapshot_guard',
             'd2a385b30f3e562780730ba281fbd6a5'),
            ('stewardship_task_state_v1',
             'c508fc733c6afdf5b68491486c266dd4')
        ) expected(name, digest)
        WHERE NOT EXISTS (SELECT 1 FROM pg_proc p
            WHERE p.oid=to_regprocedure('public.'||expected.name||'()')
              AND NOT p.prosecdef AND md5(p.prosrc)=expected.digest)) THEN
        RAISE EXCEPTION 'Migration 0292: a guard is not installed as written';
    END IF;
    IF current_setting('stewardship.migration_0292_acl') IS DISTINCT FROM (
    SELECT string_agg(p.proname||'/'||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text, ',' ORDER BY p.proname)
    FROM pg_proc p
    WHERE p.pronamespace='public'::regnamespace AND p.proname IN (
        'stewardship_family_baseline_guard_v1',
        'stewardship_family_engagement_guard_v1',
        'stewardship_portal_user_mutable_v1',
        'stewardship_source_lease_owner_guard',
        'stewardship_source_snapshot_guard',
        'stewardship_task_state_v1')) THEN
        RAISE EXCEPTION 'Migration 0292 changed a guard''s grants, owner or settings';
    END IF;
    IF EXISTS (
        SELECT 1 FROM (VALUES
            ('stewardship_family_form_baseline', 'stewardship_family_baseline_guard_v1'),
            ('stewardship_portal_user', 'stewardship_portal_user_mutable_v1'),
            ('stewardship_family_engagement', 'stewardship_family_engagement_guard_v1'),
            ('stewardship_task_run', 'stewardship_task_state_v1'),
            ('stewardship_source_lease', 'stewardship_source_lease_owner_guard'),
            ('stewardship_source_snapshot', 'stewardship_source_snapshot_guard')
        ) expected(relation, name)
        WHERE NOT EXISTS (SELECT 1 FROM pg_trigger t
            WHERE t.tgrelid=to_regclass('public.'||expected.relation)
              AND NOT t.tgisinternal AND t.tgenabled='O'
              -- BEFORE (2), each row (1), UPDATE (16).
              AND t.tgtype::integer & 19 = 19
              AND t.tgfoid=to_regprocedure('public.'||expected.name||'()'))) THEN
        RAISE EXCEPTION 'Migration 0292: a guard is not attached';
    END IF;
END
$check$;
