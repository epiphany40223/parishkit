-- Frozen forward migration file 0266 (the repository-wide file sequence,
-- assigned by the coordinator): two operational alerts about mail that waits
-- for a person (#3724, #3734).
--
-- This file is installed by its Django migration in the jobs app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- Objects:
--   ops_incident_kind            + mail_preparation_failed, send_emails_failed
--   stewardship_ops_content_v2   the kinds' titles, what to do and what their
--     end says, word for word as jobs/operational_content.py has them
--
-- The function is copied whole from its newest definition (0265's) and only
-- those lines are added. It is not SECURITY DEFINER and no file gives it a
-- REVOKE, GRANT or ALTER, so there is nothing to repeat; CREATE OR REPLACE
-- keeps the owner and grants. The closing DO block compares them with what was
-- recorded first, and refuses to commit unless both objects are installed as
-- written here.
--
-- No table, row or grant changes: the worker, which opens these incidents,
-- already may, and already reads what it judges them by. The new check locks
-- stewardship_ops_incident alone, while it reads its few rows once; every row
-- already there passes. No mail or task table is touched.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The function's grants, settings, owner, volatility and rights before it is
-- replaced, compared in the DO block. A transaction-local setting holds them:
-- the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0266_acl', (
    SELECT count(*)||':'||coalesce(string_agg(coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';'),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_ops_content_v2'), true);

-- The incident kinds: 0265's plus the new ones (operational_incidents.sql).
ALTER TABLE public.stewardship_ops_incident DROP CONSTRAINT ops_incident_kind;
ALTER TABLE "stewardship_ops_incident" ADD CONSTRAINT "ops_incident_kind" CHECK ("kind"::text = ANY(ARRAY[('database_unavailable'::varchar)::text, ('storage_integrity'::varchar)::text, ('task_failed'::varchar)::text, ('system_failure'::varchar)::text, ('source_refresh_failed'::varchar)::text, ('source_stale'::varchar)::text, ('source_tenant_mismatch'::varchar)::text, ('source_destructive_change'::varchar)::text, ('mail_provider_unavailable'::varchar)::text, ('scheduler_lag'::varchar)::text, ('worker_unavailable'::varchar)::text, ('admin_abuse'::varchar)::text, ('family_abuse'::varchar)::text, ('limiter_unavailable'::varchar)::text, ('limiter_state_lost'::varchar)::text, ('publication_ambiguous'::varchar)::text, ('production_cleanup_failed'::varchar)::text, ('backup_rpo_breach'::varchar)::text, ('backup_offsite_failed'::varchar)::text, ('backup_key_changed'::varchar)::text, ('source_retention_failing'::varchar)::text, ('purge_inconsistency'::varchar)::text, ('purge_cleanup_failed'::varchar)::text, ('automation_approved'::varchar)::text, ('automation_irreversible'::varchar)::text, ('automation_policy_change'::varchar)::text, ('automation_refused'::varchar)::text, ('web_unhealthy'::varchar)::text, ('family_submit_failed'::varchar)::text, ('update_failed'::varchar)::text, ('update_checks_stopped'::varchar)::text, ('disk_low'::varchar)::text, ('mail_preparation_failed'::varchar)::text, ('send_emails_failed'::varchar)::text]));

-- stewardship_ops_content_v2: copied whole from its newest definition (0265).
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
      WHEN kind='send_emails_failed' THEN 'At least one email of a send (an invitation, a reminder or a report email) failed before it was sent, and the site no longer tries to send it. Open Sent mail: Needs attention lists each one that was prepared. Open the email and choose Try again now; if that is greyed, the page says why. One that could not be prepared is not listed there: open Background work, show the failed tasks, open its task and retry it there. If mail is paused, resume it first. If many failed, or one fails again, ask your server operator. This alert comes again once a day while such an email is left.'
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

-- Refuse to commit unless exactly these objects are installed, with the
-- owner, grants and settings they had. It reads only the catalog.
DO $check$
DECLARE kinds text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO kinds FROM pg_constraint
     WHERE conrelid='public.stewardship_ops_incident'::regclass
       AND conname='ops_incident_kind' AND contype='c' AND convalidated;
    IF kinds IS NULL OR position('''mail_preparation_failed''' IN kinds)=0
       OR position('''send_emails_failed''' IN kinds)=0
       OR (SELECT count(*) FROM regexp_matches(kinds, '''[a-z_]+''', 'g'))<>34 THEN
        RAISE EXCEPTION 'Migration 0266: ops_incident_kind does not admit exactly the 34 kinds';
    END IF;
    -- One definition, not a definer, with its fixed volatility and the body
    -- written here (the md5). The search path is compared below.
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND NOT p.prosecdef
          AND p.proname='stewardship_ops_content_v2' AND p.provolatile='s'
          AND pg_get_function_identity_arguments(p.oid)='notice uuid, deployment_mode text, configuration uuid'
          AND md5(p.prosrc)='c0679f86cd3abc11034895bce0cffceb')<>1 THEN
        RAISE EXCEPTION 'Migration 0266 did not replace stewardship_ops_content_v2';
    END IF;
    IF (SELECT count(*)||':'||coalesce(string_agg(coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';'),'')
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='stewardship_ops_content_v2')
        IS DISTINCT FROM current_setting('stewardship.migration_0266_acl') THEN
        RAISE EXCEPTION 'Migration 0266 changed the replaced function''s grants, owner or settings';
    END IF;
END
$check$;
