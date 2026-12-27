-- Frozen forward migration file 0283 (the repository-wide file sequence): the
-- incidents that had no end get one, and two failures get a kind of their own
-- (#3766; background processing spec, "How an incident ends").
--
-- This file is installed by its Django migration in the jobs app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- Objects:
--   ops_incident_kind     + backup_key_unusable, retry_refusal_unrecorded,
--     which were filed as system_failure, so that one could hold back the other
--   ops_incident_action   + remind
--   stewardship_ops_incident_state_v1        the new action tells a failure that
--     fell in the pause between repeats, never before the pause is over; the end
--     of a kind that ends by six quiet hours leaves its last notice time alone;
--     a clock that was put back holds an episode still instead of refusing it
--   stewardship_ops_incident_notice_v1       that end records no notice
--   stewardship_ops_log_receipt_binding_v1   the two entries open their own kinds
--   stewardship_ops_content_v2               the words, as
--     jobs/operational_content.py has them
--
-- Each function is copied whole from its newest definition (0226, 0214, 0248 and
-- 0275) and only those lines change. The notice and the receipt functions are
-- SECURITY DEFINER, which their statements name, as they do each search_path. No
-- file gives one of the four an ALTER; CREATE OR REPLACE keeps the owner, the
-- grants (0001's REVOKEs) and the triggers. The closing DO block compares them.
--
-- No row, table or grant changes. An incident open now keeps its kind: a
-- system_failure ends by six quiet hours, whatever opened it. The worker decides
-- when; the release before this one, if it runs on this schema, never sends
-- "remind", still files both entries as system_failure, which is admitted, and
-- ends nothing by quiet, so it alerts as it always did. The new checks lock
-- stewardship_ops_incident alone while its few rows are read; all of them pass.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The functions' grants, settings, owners, volatility and rights before they are
-- replaced, compared in the DO block. A transaction-local setting holds them:
-- the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0283_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';' ORDER BY p.proname,p.oid)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_ops_incident_state_v1','stewardship_ops_incident_notice_v1',
        'stewardship_ops_log_receipt_binding_v1','stewardship_ops_content_v2')), true);

ALTER TABLE public.stewardship_ops_incident DROP CONSTRAINT ops_incident_kind;
ALTER TABLE "stewardship_ops_incident" ADD CONSTRAINT "ops_incident_kind" CHECK ("kind"::text = ANY(ARRAY[('database_unavailable'::varchar)::text, ('storage_integrity'::varchar)::text, ('task_failed'::varchar)::text, ('system_failure'::varchar)::text, ('source_refresh_failed'::varchar)::text, ('source_stale'::varchar)::text, ('source_tenant_mismatch'::varchar)::text, ('source_destructive_change'::varchar)::text, ('mail_provider_unavailable'::varchar)::text, ('scheduler_lag'::varchar)::text, ('worker_unavailable'::varchar)::text, ('admin_abuse'::varchar)::text, ('family_abuse'::varchar)::text, ('limiter_unavailable'::varchar)::text, ('limiter_state_lost'::varchar)::text, ('publication_ambiguous'::varchar)::text, ('production_cleanup_failed'::varchar)::text, ('backup_rpo_breach'::varchar)::text, ('backup_offsite_failed'::varchar)::text, ('backup_key_changed'::varchar)::text, ('source_retention_failing'::varchar)::text, ('purge_inconsistency'::varchar)::text, ('purge_cleanup_failed'::varchar)::text, ('automation_approved'::varchar)::text, ('automation_irreversible'::varchar)::text, ('automation_policy_change'::varchar)::text, ('automation_refused'::varchar)::text, ('web_unhealthy'::varchar)::text, ('family_submit_failed'::varchar)::text, ('update_failed'::varchar)::text, ('update_checks_stopped'::varchar)::text, ('disk_low'::varchar)::text, ('mail_preparation_failed'::varchar)::text, ('send_emails_failed'::varchar)::text, ('backup_key_unusable'::varchar)::text, ('retry_refusal_unrecorded'::varchar)::text]));
ALTER TABLE public.stewardship_ops_incident DROP CONSTRAINT ops_incident_action;
ALTER TABLE "stewardship_ops_incident" ADD CONSTRAINT "ops_incident_action" CHECK ("action"::text = ANY(ARRAY[('observe'::varchar)::text, ('remind'::varchar)::text, ('resolve'::varchar)::text]));

-- The state trigger, copied whole from 0226.
CREATE OR REPLACE FUNCTION public.stewardship_ops_incident_state_v1()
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
        IF NEW.level='CRITICAL' THEN NEW.last_notice_at := NEW.first_seen; END IF;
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
        IF OLD.last_notice_at IS NOT NULL AND OLD.kind<>'backup_key_changed' THEN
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
        IF OLD.level='CRITICAL' OR NEW.signal_level='CRITICAL'
           OR instant-OLD.first_seen >= make_interval(secs=>OLD.escalation_seconds) THEN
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

-- The notice trigger, copied whole from 0214.
CREATE OR REPLACE FUNCTION public.stewardship_ops_incident_notice_v1()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE notice_phase text;
BEGIN
    IF TG_OP='INSERT' AND NEW.level='CRITICAL' THEN notice_phase := 'opened';
    ELSIF TG_OP='UPDATE' THEN
        IF NEW.resolved_at IS NOT NULL THEN
            -- A backup key change is announced once (#2637): no notice
            -- when its key-change window ends.
            IF OLD.last_notice_at IS NOT NULL AND NEW.kind<>'backup_key_changed' THEN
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

-- Which kind each log entry opens, copied whole from 0248.
CREATE OR REPLACE FUNCTION public.stewardship_ops_log_receipt_binding_v1()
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

-- The alerts' words, copied whole from 0275.
CREATE OR REPLACE FUNCTION public.stewardship_ops_content_v2(notice uuid, deployment_mode text,
    configuration uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE n stewardship_ops_notice%ROWTYPE; kind text; title text; status text;
    instruction text; labels text[]; vals text[]; body text; html text; i integer;
BEGIN
    IF deployment_mode IS NULL OR deployment_mode NOT IN ('testing','production') THEN
      RAISE EXCEPTION 'Operational mode is invalid' USING ERRCODE='23514'; END IF;
    SELECT * INTO STRICT n FROM stewardship_ops_notice WHERE id=notice;
    SELECT incident.kind INTO STRICT kind FROM stewardship_ops_incident incident WHERE id=n.incident_id;
    title:=CASE kind
      WHEN 'database_unavailable' THEN 'Database unavailable'
      WHEN 'storage_integrity' THEN 'Storage integrity requires attention'
      WHEN 'task_failed' THEN 'Background task failed'
      WHEN 'system_failure' THEN 'System operation requires attention'
      WHEN 'source_refresh_failed' THEN 'Parish data refresh failed'
      WHEN 'source_stale' THEN 'Parish data refresh is overdue'
      WHEN 'source_tenant_mismatch' THEN 'Parish data organization mismatch'
      WHEN 'source_destructive_change' THEN 'Unexpected parish data loss'
      WHEN 'mail_provider_unavailable' THEN 'Email sending failed'
      WHEN 'scheduler_lag' THEN 'Scheduled work is overdue'
      WHEN 'worker_unavailable' THEN 'Background worker unavailable'
      WHEN 'admin_abuse' THEN 'Sustained Admin sign-in abuse'
      WHEN 'family_abuse' THEN 'Sustained Family sign-in abuse'
      WHEN 'limiter_unavailable' THEN 'Sign-in rate limiter unavailable'
      WHEN 'limiter_state_lost' THEN 'Sign-in rate limiter state was lost'
      WHEN 'publication_ambiguous' THEN 'Parish data publication is uncertain'
      WHEN 'production_cleanup_failed' THEN 'Campaign preparation cleanup failed'
      WHEN 'backup_rpo_breach' THEN 'Required backup is overdue'
      WHEN 'backup_offsite_failed' THEN 'Off-site backup copy failed'
      WHEN 'backup_key_changed' THEN 'Backup encryption key changed'
      WHEN 'source_retention_failing' THEN 'Parish data cleanup keeps failing'
      WHEN 'purge_inconsistency' THEN 'Campaign purge is inconsistent'
      WHEN 'purge_cleanup_failed' THEN 'Campaign purge cleanup failed'
      WHEN 'automation_approved' THEN 'An automation session was approved'
      WHEN 'automation_irreversible' THEN 'An automation session took an irreversible action'
      WHEN 'automation_policy_change' THEN 'An automation session changed user access, integration keys or notification settings'
      WHEN 'automation_refused' THEN 'An automation session was refused'
      WHEN 'web_unhealthy' THEN 'Web server is not responding'
      WHEN 'family_submit_failed' THEN 'A response from a Family was not saved in full'
      WHEN 'update_failed' THEN 'The server could not update Stewardship'
      WHEN 'update_checks_stopped' THEN 'The server may have stopped looking for updates'
      WHEN 'disk_low' THEN 'The server disk is filling up'
      WHEN 'mail_preparation_failed' THEN 'Preparing mail after going live failed'
      WHEN 'send_emails_failed' THEN 'Email of a send failed before it was sent'
      WHEN 'backup_key_unusable' THEN 'Backup refused: no usable backup encryption key'
      WHEN 'retry_refusal_unrecorded' THEN 'A refused email address could not be set aside'
    END;
    IF title IS NULL THEN RAISE EXCEPTION 'Operational kind is invalid' USING ERRCODE='23514'; END IF;
    status:=CASE n.phase WHEN 'resolved' THEN 'RESOLVED' ELSE n.level END;
    instruction:=CASE WHEN n.phase='resolved' AND kind='backup_key_changed'
      THEN 'The backup encryption key change is no longer recent. If you have not already, ask the server operator to confirm that each kept copy of the private key opens a new backup, as the backup runbook describes.'
      WHEN n.phase='resolved' AND kind IN ('automation_approved','automation_irreversible',
        'automation_policy_change','automation_refused')
      THEN 'No further automation events of this kind in the last hour. Review the automation notices on the Admin dashboard if you have not already.'
      WHEN n.phase='resolved' AND kind='family_submit_failed'
      THEN 'The failure is no longer current: each Family has submitted since, or an Administrator acknowledged the problem, or a day has passed. If a Family still has not submitted, contact them.'
      WHEN n.phase='resolved' AND kind IN ('update_failed','update_checks_stopped')
      THEN 'The server no longer reports this problem. The last line of Home shows the installed version and what is known about updates.'
      WHEN n.phase='resolved' AND kind='mail_provider_unavailable'
      THEN 'The mail service answers, but email to Families may still be stopped. Open System health: its Mail tile says whether it is, and what to do.'
      WHEN n.phase='resolved' AND kind='disk_low'
      THEN 'The server has enough free disk space again. Open System health: its Version and services tile says how much is free.'
      WHEN n.phase='resolved' AND kind='mail_preparation_failed'
      THEN 'That mail is prepared now, or is no longer needed. Scheduled mail goes out again, unless it is paused or stopped. The Mail queue shows what is being sent.'
      WHEN n.phase='resolved' AND kind='send_emails_failed'
      THEN 'No email that failed before it was sent waits for you any more. Each was tried again or stopped, or is no longer needed or possible. Sent mail shows what became of the emails that were made.'
      WHEN n.phase='resolved' AND kind='backup_key_unusable'
      THEN 'A backup has finished again, so the site has a usable backup encryption key.'
      WHEN n.phase='resolved' AND kind='production_cleanup_failed'
      THEN 'The cleanup has finished, or the go-live was stopped. Go live shows which.'
      -- Never sent: only Python shows these words, in System logs (#3766).
      WHEN n.phase='resolved' AND kind IN ('task_failed','storage_integrity','system_failure','retry_refusal_unrecorded')
      THEN 'It has not happened again in six hours. That does not show that the cause is gone, so look into it if nobody has.'
      WHEN n.phase='resolved'
      THEN 'This condition has recovered. Review the operational log if follow-up is needed.'
      WHEN kind='backup_key_changed' THEN 'A backup in the last two days was sealed to a different encryption key than the backup before it. Unless the server operator installed a new key on purpose, new backups may not open with the kept private key. Ask the operator to open the newest backup with each kept copy of the private key, as the backup runbook describes.'
      WHEN kind IN ('automation_approved','automation_irreversible',
        'automation_policy_change','automation_refused')
      THEN 'Review the automation notices on the Admin dashboard. They name the automation session and what it did.'
      WHEN kind='source_retention_failing' THEN 'Removing old ParishSoft copies was skipped by the last three refreshes, or kept stopping at its time or lock limits with old copies left, so the database keeps growing. Refreshes still work. Ask the server operator to check the System log and the worker log for the cause.'
      WHEN kind='web_unhealthy' THEN 'The web server has not answered three health checks in a row, a minute apart, so the Admin and Family portals may not be loading. Docker restarts web only if it stops running. Ask the server operator to restart web from the Compose directory of the deployment (docker compose ... restart web) and to check its log.'
      WHEN kind='family_submit_failed' THEN 'A Family pressed Submit and the system failed, so all or part of their response was not saved. Open System health, which names the Family and says what was lost. Check the latest review decisions on their requests, then report the problem to the server operator with the Family DUID and the time.'
      WHEN kind='update_failed' THEN 'The server tried to update Stewardship and could not. The site normally keeps working with the version it has; if it does not open, call your IT person at once. Otherwise open Home, which says what happened and what to do.'
      WHEN kind='update_checks_stopped' THEN 'No check for updates has worked for three days or more, or the report of the updater on the server cannot be used. The site itself keeps working, but newer versions, security fixes among them, may not be installed. Ask your IT person to look at the updater on the server.'
      WHEN kind='mail_provider_unavailable' THEN 'Email to Families may have stopped. Open System health: its Mail tile says what happened and what to do.'
      WHEN kind='disk_low' THEN 'The server is running out of disk space. Backups and updates may soon fail, and a full disk stops the site. Ask your server operator to free some space or enlarge the disk. Open System health: its Version and services tile says how much is free.'
      WHEN kind='mail_preparation_failed' THEN 'The site could not prepare the mail that was already due when the campaign went live. No invitation, reminder or report email goes out until that is done. Open Production activation and choose Retry, if nobody has yet. If it fails again, ask your server operator.'
      WHEN kind='send_emails_failed' THEN 'At least one email of a send (an invitation, a reminder or a report email) failed before it was sent, and the site no longer tries to send it. Open Sent mail: Needs attention lists each one that was prepared. Open the email and choose Try again now; if that is greyed, the page says why. One that could not be prepared is not listed there: open Background work, show the failed tasks, open its task and retry it there. If mail is paused, resume it first. If many failed, or one fails again, ask your server operator. Once the cause is fixed, you can try many again at once: on Sent mail, choose Failed (before it was sent) under Delivery, select the emails and choose Try again now. This alert comes again once a day while such an email is left.'
      WHEN kind='backup_key_unusable' THEN 'A backup was refused because the site has no usable backup encryption key. No backup is made until that is put right. Ask your server operator to install the key, as the backup runbook describes. This alert ends when a backup has finished again.'
      WHEN kind='retry_refusal_unrecorded' THEN 'The mail service refused an email address for good, but the site could not set the address aside, so later emails still go to it. Open System health: its Mail tile links the email and says what to do.'
      ELSE 'Administrator attention is required. Review the operational log for details.' END;
    labels:=ARRAY['Status','Notification','Deployment mode','First observed',
      'Latest observation','Occurrences','Incident reference'];
    vals:=ARRAY[status,n.phase,initcap(deployment_mode),
      stewardship_alert_time_v1(n.first_seen,configuration),
      stewardship_alert_time_v1(n.observed_at,configuration),
      to_char(n.occurrences,'FM9,999,999,999,999,999,999'),n.incident_id::text];
    body:=title||E'\n\n'||instruction||E'\n\n';
    html:='<h2>'||title||'</h2><p>'||instruction||'</p><dl>';
    FOR i IN 1..array_length(labels,1) LOOP
      body:=body||CASE WHEN i>1 THEN E'\n' ELSE '' END||labels[i]||': '||vals[i];
      html:=html||'<dt>'||labels[i]||'</dt><dd>'||vals[i]||'</dd>';
    END LOOP;
    RETURN jsonb_build_object('subject','['||upper(deployment_mode)||'] '||status||': '||title,
      'html',html||'</dl>','text',body);
END $$;

-- Refuse to commit unless exactly these objects are installed, still bound to
-- their triggers, with the owner, grants and settings they had. It reads only
-- the catalog.
DO $check$
DECLARE kinds text; actions text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO kinds FROM pg_constraint
     WHERE conrelid='public.stewardship_ops_incident'::regclass
       AND conname='ops_incident_kind' AND contype='c' AND convalidated;
    IF kinds IS NULL OR position('''backup_key_unusable''' IN kinds)=0
       OR position('''retry_refusal_unrecorded''' IN kinds)=0
       OR (SELECT count(*) FROM regexp_matches(kinds, '''[a-z_]+''', 'g'))<>36 THEN
        RAISE EXCEPTION 'Migration 0283: ops_incident_kind does not admit exactly the 36 kinds';
    END IF;
    SELECT pg_get_constraintdef(oid) INTO actions FROM pg_constraint
     WHERE conrelid='public.stewardship_ops_incident'::regclass
       AND conname='ops_incident_action' AND contype='c' AND convalidated;
    IF actions IS NULL OR position('''remind''' IN actions)=0
       OR position('''observe''' IN actions)=0 OR position('''resolve''' IN actions)=0
       OR (SELECT count(*) FROM regexp_matches(actions, '''[a-z_]+''', 'g'))<>3 THEN
        RAISE EXCEPTION 'Migration 0283: ops_incident_action does not admit exactly the 3 actions';
    END IF;
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN ('stewardship_ops_incident_state_v1','stewardship_ops_incident_notice_v1',
        'stewardship_ops_log_receipt_binding_v1','stewardship_ops_content_v2'))<>4
       OR (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public'
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND (p.proname,p.prosecdef,p.provolatile::text,md5(p.prosrc)) IN (
            ('stewardship_ops_incident_state_v1',false,'v','de33958d779e4636e8d23374a0dd17e6'),
            ('stewardship_ops_incident_notice_v1',true,'v','10bebf4a034c08c321e248e0938407f7'),
            ('stewardship_ops_log_receipt_binding_v1',true,'v','531ae6da2bb490a8f981367665c0f286'),
            ('stewardship_ops_content_v2',false,'s','c0a7b0ba22cee727446aa6a2dcfed460')))<>4 THEN
        RAISE EXCEPTION 'Migration 0283: the four functions are not installed as written';
    END IF;
    IF (SELECT count(*) FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
        WHERE t.tgenabled='O' AND NOT t.tgisinternal
          AND (t.tgrelid::regclass::text,t.tgname::text,p.proname::text,t.tgtype::int) IN (
            ('stewardship_ops_incident','stewardship_ops_incident_state_guard',
             'stewardship_ops_incident_state_v1',31),
            ('stewardship_ops_incident','stewardship_ops_incident_notice',
             'stewardship_ops_incident_notice_v1',21),
            ('stewardship_ops_log_receipt','stewardship_ops_log_receipt_binding',
             'stewardship_ops_log_receipt_binding_v1',7)))<>3 THEN
        RAISE EXCEPTION 'Migration 0283: a replaced function does not guard its table';
    END IF;
    IF current_setting('stewardship.migration_0283_acl') IS DISTINCT FROM (
        SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';' ORDER BY p.proname,p.oid)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_ops_incident_state_v1','stewardship_ops_incident_notice_v1',
        'stewardship_ops_log_receipt_binding_v1','stewardship_ops_content_v2')) THEN
        RAISE EXCEPTION 'Migration 0283 changed a replaced function''s grants, owner or settings';
    END IF;
END
$check$;
