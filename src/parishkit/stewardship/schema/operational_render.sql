-- Independent fixed-content admission for outbox SQL writers. The private
-- helper also recompiles these facts; it never trusts stored arbitrary prose.
-- Contract tests compare every closed kind/phase against operational_content.py.
-- Dropped by migration 0043_alert_local_time.sql (#967), which adds
-- stewardship_ops_content_v2 with times in the parish zone; kept here so
-- the earlier frozen files that replace it still apply on a fresh install.
CREATE FUNCTION public.stewardship_ops_content_v1(notice uuid, deployment_mode text)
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
      WHEN 'mail_provider_unavailable' THEN 'Email provider unavailable'
      WHEN 'scheduler_lag' THEN 'Scheduled work is overdue'
      WHEN 'worker_unavailable' THEN 'Background worker unavailable'
      WHEN 'admin_abuse' THEN 'Sustained administration login abuse'
      WHEN 'family_abuse' THEN 'Sustained Family login abuse'
      WHEN 'limiter_unavailable' THEN 'Login rate limiter unavailable'
      WHEN 'limiter_state_lost' THEN 'Login rate limiter state was lost'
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
    END;
    IF title IS NULL THEN RAISE EXCEPTION 'Operational kind is invalid' USING ERRCODE='23514'; END IF;
    status:=CASE n.phase WHEN 'resolved' THEN 'RESOLVED' ELSE n.level END;
    instruction:=CASE WHEN n.phase='resolved' AND kind='backup_key_changed'
      THEN 'The backup encryption key change is no longer recent. If you have not already, ask the server operator to confirm that each kept copy of the private key opens a new backup, as the backup runbook describes.'
      WHEN n.phase='resolved' AND kind IN ('automation_approved','automation_irreversible',
        'automation_policy_change','automation_refused')
      THEN 'No further automation events of this kind in the last hour. Review the automation notices on the Admin dashboard if you have not already.'
      WHEN n.phase='resolved'
      THEN 'This condition has recovered. Review the operational log if follow-up is needed.'
      WHEN kind='backup_key_changed' THEN 'A backup in the last two days was sealed to a different encryption key than the backup before it. Unless the server operator installed a new key on purpose, new backups may not open with the kept private key. Ask the operator to open the newest backup with each kept copy of the private key, as the backup runbook describes.'
      WHEN kind IN ('automation_approved','automation_irreversible',
        'automation_policy_change','automation_refused')
      THEN 'Review the automation notices on the Admin dashboard. They name the automation session and what it did.'
      WHEN kind='source_retention_failing' THEN 'Removing old ParishSoft copies was skipped by the last three refreshes, or kept stopping at its time or lock limits with old copies left, so the database keeps growing. Refreshes still work. Ask the server operator to check the System log and the worker log for the cause.'
      WHEN kind='web_unhealthy' THEN 'The web server has not answered three health checks in a row, a minute apart, so the Admin and Family portals may not be loading. Docker restarts web only if it stops running. Ask the server operator to restart web from the Compose directory of the deployment (docker compose ... restart web) and to check its log.'
      ELSE 'Administrator attention is required. Review the operational log for details.' END;
    labels:=ARRAY['Status','Notification','Deployment mode','First observed',
      'Latest observation','Occurrences','Incident reference'];
    vals:=ARRAY[status,n.phase,initcap(deployment_mode),
      to_char(n.first_seen AT TIME ZONE 'UTC','MM/DD/YYYY HH24:MI:SS "UTC"'),
      to_char(n.observed_at AT TIME ZONE 'UTC','MM/DD/YYYY HH24:MI:SS "UTC"'),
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

CREATE FUNCTION public.stewardship_ops_render_matches_v1(proposed jsonb, notice uuid,
    configuration uuid, address text, deployment_mode text)
RETURNS boolean LANGUAGE plpgsql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE email jsonb; content jsonb; candidate jsonb; about text; ended boolean;
    said text; named text; before text; older text; earlier text;
BEGIN
    SELECT settings INTO email FROM stewardship_applied_integration
      WHERE configuration_id=configuration AND kind='email';
    IF email IS NULL OR address IS NULL THEN RETURN false; END IF;
    content:=stewardship_ops_content_v2(notice,deployment_mode,configuration);
    -- A release before 0310, 0309, 0306, 0305, 0299 or 0297 has other words. Its
    -- start check refuses this schema; should it ever run here, take its sentence
    -- for this very notice, and nothing else, in place of the one said now.
    IF proposed->>'text' IS DISTINCT FROM content->>'text' THEN
      SELECT incident.kind,n.phase='resolved' INTO STRICT about,ended
        FROM stewardship_ops_notice n
        JOIN stewardship_ops_incident incident ON incident.id=n.incident_id WHERE n.id=$2;
      said:=split_part(content->>'text',E'\n\n',2);
      -- Whom 0310 names otherwise; every release before it has those words.
      named:=CASE WHEN NOT ended AND about IN ('mail_preparation_failed','send_emails_failed',
          'task_failed')
        THEN replace(said,'ask your IT person.','ask your server operator.') ELSE said END;
      -- What 0309 replaced; what 0306 added; what 0305 replaced, the same since
      -- before 0297; what 0299 did.
      before:=CASE WHEN NOT ended AND about='production_cleanup_failed'
        THEN 'Administrator attention is required. Open Go live for details.'
        WHEN NOT ended AND about='source_refresh_failed'
        THEN replace(said,' If you are going live, also open Go live: it says whether you must do something.','')
        WHEN ended AND about='mail_provider_unavailable'
        THEN 'The mail service answers, but email to Families may still be stopped. Open System health: its Mail tile says whether it is, and what to do.'
        WHEN NOT ended AND about='send_emails_failed'
        THEN replace(named,'Open Sent mail: Failed (before it was sent) lists each one that was prepared.',
          'Open Sent mail: Needs attention lists each one that was prepared.')
        WHEN ended AND about IN ('scheduler_lag','limiter_unavailable',
          'limiter_state_lost','admin_abuse','family_abuse')
        THEN 'This condition has recovered. Open System logs if follow-up is needed.'
        WHEN NOT ended AND about IN ('scheduler_lag','limiter_unavailable',
          'limiter_state_lost','admin_abuse','family_abuse','storage_integrity')
        THEN 'Administrator attention is required. Open System logs for details.'
        WHEN NOT ended AND about='web_unhealthy' THEN 'The web server has not answered three health checks in a row, a minute apart, so the Admin and Family portals may not be loading. Docker restarts web only if it stops running. Ask the server operator to restart web from the Compose directory of the deployment (docker compose ... restart web) and to check its log.'
        ELSE named END;
      -- What 0297 replaced.
      older:=CASE WHEN before LIKE 'This condition has recovered. Open %'
          OR ended AND about='backup_offsite_failed'
        THEN 'This condition has recovered. Review the operational log if follow-up is needed.'
        WHEN about LIKE 'automation_%'
        THEN replace(before,'on Automation access','on the Admin dashboard')
        WHEN before LIKE 'Administrator attention is required. Open %'
          OR NOT ended AND about IN ('task_failed','source_refresh_failed','source_stale',
            'source_destructive_change','source_tenant_mismatch',
            'backup_rpo_breach','backup_offsite_failed')
        THEN 'Administrator attention is required. Review the operational log for details.'
        ELSE before END;
      FOREACH earlier IN ARRAY CASE WHEN named=said THEN ARRAY[before,older]
          ELSE ARRAY[named,before,older] END LOOP
        -- The words are plain text, the same in the subject, the HTML and the text.
        candidate:=replace(replace(content::text,said,earlier),'Report figures did not verify',
          'Storage integrity requires attention')::jsonb;
        IF proposed->>'text'=candidate->>'text' THEN content:=candidate; EXIT; END IF;
      END LOOP;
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
