-- Frozen forward migration file 0297 (the repository-wide file sequence): alerts
-- say what still works and what to do on the page they link (#4195; background
-- processing spec, "Critical errors and notification").
--
-- This file is installed by its Django migration in the jobs app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- Objects:
--   stewardship_ops_content_v2         the words, as jobs/operational_content.py
--     has them: a text of their own for seven kinds, the linked page's name in
--     the two general sentences, and Automation access for the automation kinds
--   stewardship_ops_render_matches_v1  also takes the sentences they replace
--
-- The outbox takes an alert only if its text is the one SQL makes of it, byte for
-- byte. An alert recorded or queued before the upgrade is sent after it, since
-- dispatch renders it again. As a second safeguard the comparison takes the older
-- sentence too, of the same notice and with the same facts. The release before this
-- one would need it if it ever ran on this schema, which its start check refuses
-- (runtime_database.require_current_schema). No other text gets in.
--
-- Both functions are copied whole from their newest definitions (0295 and 0043)
-- and only those lines are new. CREATE OR REPLACE keeps the owner and the grants;
-- the closing DO block compares them. No row, table or grant changes, nor when an
-- alert opens, repeats or ends. An alert already sent keeps its words.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The functions' grants, settings, owner, volatility and rights before they are
-- replaced, compared in the DO block. A transaction-local setting holds them:
-- the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0297_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_ops_content_v2',
        'stewardship_ops_render_matches_v1')), true);

-- The alerts' words, copied whole from 0295.
CREATE OR REPLACE FUNCTION public.stewardship_ops_content_v2(notice uuid, deployment_mode text,
    configuration uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE n stewardship_ops_notice%ROWTYPE; kind text; title text; status text;
    instruction text; labels text[]; vals text[]; body text; html text; i integer; page text;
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
      WHEN 'families_lost' THEN 'A ParishSoft refresh left fewer Families in the campaign'
      WHEN 'clock_set_back' THEN 'The server clock was set back'
    END;
    IF title IS NULL THEN RAISE EXCEPTION 'Operational kind is invalid' USING ERRCODE='23514'; END IF;
    status:=CASE n.phase WHEN 'resolved' THEN 'RESOLVED' ELSE n.level END;
    -- The page the alert's link opens (PAGES), for the general sentences alone.
    page:=CASE WHEN kind='production_cleanup_failed' THEN 'Go live'
      WHEN kind IN ('storage_integrity','system_failure','scheduler_lag','admin_abuse',
        'family_abuse','limiter_unavailable','limiter_state_lost','web_unhealthy') THEN 'System logs'
      ELSE 'System health' END;
    instruction:=CASE WHEN n.phase='resolved' AND kind='backup_key_changed'
      THEN 'The backup encryption key change is no longer recent. If you have not already, ask the server operator to confirm that each kept copy of the private key opens a new backup, as the backup runbook describes.'
      WHEN n.phase='resolved' AND kind IN ('automation_approved','automation_irreversible',
        'automation_policy_change','automation_refused')
      THEN 'No further automation events of this kind in the last hour. Review the automation notices on Automation access if you have not already.'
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
      -- Never sent either (#4052).
      WHEN n.phase='resolved' AND kind='families_lost'
      THEN 'This warning ends when most of the Families are back, or after a week. If the campaign loses more Families, a new warning starts.'
      WHEN n.phase='resolved' AND kind='clock_set_back'
      THEN 'The clock has caught up with the time from before it was set back. Work and email that waited for that start again by themselves. If nobody has checked the time setting of the server yet, ask your server operator to do so.'
      WHEN n.phase='resolved' AND kind='backup_offsite_failed'
      THEN 'A copy was made, the newest backup still waits for its copy, or off-site copies were turned off. Open System health: its Backups tile says which.'
      WHEN n.phase='resolved'
      THEN 'This condition has recovered. Open '||page||' if follow-up is needed.'
      WHEN kind='backup_key_changed' THEN 'A backup in the last two days was sealed to a different encryption key than the backup before it. Unless the server operator installed a new key on purpose, new backups may not open with the kept private key. Ask the operator to open the newest backup with each kept copy of the private key, as the backup runbook describes.'
      WHEN kind IN ('automation_approved','automation_irreversible',
        'automation_policy_change','automation_refused')
      THEN 'Review the automation notices on Automation access. They name the automation session and what it did.'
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
      WHEN kind='families_lost' THEN 'The campaign has noticeably fewer Families than before. Those that are gone get no email and cannot sign in. Look in ParishSoft. If they are missing by mistake, put them back, then choose Refresh now on Refresh from ParishSoft. Otherwise they return only with the next scheduled refresh. If this is right, there is nothing to do. Open System health: its ParishSoft refresh tile says how many there are and were.'
      WHEN kind='clock_set_back' THEN 'The clock of the server went back by more than five minutes. Ask your server operator to check the date and time of the server now. If they are wrong, nobody can sign in to this portal with Google, and email can be refused, until the operator corrects them, best with time synchronization. If they are right, Administrators may have to sign in again, and work and email queued before that start again by themselves when the clock has caught up. If that takes more than a day, ask your server operator for help. The Family form keeps working. Open System health: its Version and services tile says by about how much the clock went back, and when that work starts again.'
      WHEN kind='task_failed' THEN 'This does not stop the Family form: the work is done behind the scenes, such as updating the report figures. Open Background work, which lists the failed tasks, newest first. The page of the task says where to find the cause. If it has no Retry button, ask your server operator.'
      WHEN kind='source_refresh_failed' THEN 'The site keeps using the ParishSoft data it already has, and the next scheduled refresh may put this right. If emails to Families are going out, look into it once they are sent. Open System health: its ParishSoft refresh tile says what is known, and links what to do next.'
      WHEN kind='source_stale' THEN 'The site keeps using the ParishSoft data it already has, without the changes made there since. If emails to Families are going out, look into it once they are sent. Open System health: its ParishSoft refresh tile says how old the data is, and links Refresh from ParishSoft.'
      WHEN kind='source_destructive_change' THEN 'Nothing was removed: a ParishSoft refresh would have removed too much, so it was refused. Later ones are refused too until this is settled. The site keeps using the data it already has. Open System health: its ParishSoft refresh tile says what to do.'
      WHEN kind='source_tenant_mismatch' THEN 'The ParishSoft key or settings no longer match the organization of this site, so no new data is loaded. The site keeps using the data it already has. Check with the parish before you change anything. Open System health: its ParishSoft refresh tile says more.'
      WHEN kind='backup_rpo_breach' THEN 'This does not stop the site, but its newest changes are in no backup. Ask your server operator to check the backup schedule. Open System health: its Backups tile says when the last backup finished, if any has.'
      WHEN kind='backup_offsite_failed' THEN 'This does not stop the backups on the server, but at least one recent backup has no off-site copy. Open System health: its Backups tile says what is known, and links the settings, Off-site backups (Google Drive). Choose Test access there. If it passes, ask your server operator.'
      ELSE 'Administrator attention is required. Open '||page||' for details.' END;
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

-- The outbox's comparison of an alert, copied whole from 0043.
CREATE OR REPLACE FUNCTION public.stewardship_ops_render_matches_v1(proposed jsonb, notice uuid,
    configuration uuid, address text, deployment_mode text)
RETURNS boolean LANGUAGE plpgsql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE email jsonb; content jsonb; said text; earlier text;
BEGIN
    SELECT settings INTO email FROM stewardship_applied_integration
      WHERE configuration_id=configuration AND kind='email';
    IF email IS NULL OR address IS NULL THEN RETURN false; END IF;
    content:=stewardship_ops_content_v2(notice,deployment_mode,configuration);
    -- The release before 0297 says what to do in other words. Its start check
    -- refuses this schema; should it ever run here, take its sentence for
    -- this very notice, and nothing else, in place of the one said now.
    IF proposed->>'text' IS DISTINCT FROM content->>'text' THEN
      said:=split_part(content->>'text',E'\n\n',2);
      earlier:=CASE WHEN said LIKE 'This condition has recovered. Open %'
          OR said LIKE 'A copy was made, the newest backup still waits%'
        THEN 'This condition has recovered. Review the operational log if follow-up is needed.'
        WHEN said LIKE '%the automation notices on Automation access%'
        THEN replace(said,'on Automation access','on the Admin dashboard')
        WHEN said LIKE 'Administrator attention is required. Open %'
          OR EXISTS(SELECT 1 FROM stewardship_ops_notice n
            JOIN stewardship_ops_incident incident ON incident.id=n.incident_id
            WHERE n.id=$2 AND n.phase<>'resolved' AND incident.kind IN ('task_failed',
              'source_refresh_failed','source_stale',
              'source_destructive_change','source_tenant_mismatch',
              'backup_rpo_breach','backup_offsite_failed'))
        THEN 'Administrator attention is required. Review the operational log for details.' END;
      IF earlier IS NOT NULL THEN
        content:=content||jsonb_build_object('html',replace(content->>'html',said,earlier),
          'text',replace(content->>'text',said,earlier));
      END IF;
    END IF;
    RETURN (proposed->>'configuration_id')::uuid=configuration
      AND proposed->>'template_id' IS NULL
      AND proposed->>'sender'=email->>'sender'
      AND proposed->>'reply_to'=email->>'reply_to'
      AND proposed->'intended_recipients'=jsonb_build_array(address)
      AND proposed->'routed_recipients'=jsonb_build_array(address)
      AND proposed->>'subject'=content->>'subject'
      AND proposed->>'html'=content->>'html'
      AND proposed->>'text'=content->>'text';
END $$;

-- Refuse to commit unless exactly these bodies are installed, once each, with the
-- owner, grants and settings they had. It reads only the catalog.
DO $check$
BEGIN
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN ('stewardship_ops_content_v2',
            'stewardship_ops_render_matches_v1'))<>2
       OR (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND NOT p.prosecdef AND p.provolatile='s'
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND (p.proname,md5(p.prosrc)) IN (
            ('stewardship_ops_content_v2','2fd4e985f11bf187ba1d10204ae19020'),
            ('stewardship_ops_render_matches_v1','e57d8c39260cc2a02a17f43159042a1f')))<>2 THEN
        RAISE EXCEPTION 'Migration 0297: the alert functions are not installed as written';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        JOIN pg_class c ON c.oid='public.stewardship_ops_notice'::regclass
        WHERE n.nspname='public' AND p.proname IN ('stewardship_ops_content_v2',
            'stewardship_ops_render_matches_v1') AND p.proowner<>c.relowner) THEN
        RAISE EXCEPTION 'Migration 0297: an alert function has another owner than the alerts';
    END IF;
    IF current_setting('stewardship.migration_0297_acl') IS DISTINCT FROM (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text,';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN ('stewardship_ops_content_v2',
        'stewardship_ops_render_matches_v1')) THEN
        RAISE EXCEPTION 'Migration 0297 changed a replaced function''s grants, owner or settings';
    END IF;
END
$check$;
