-- Fresh-install Admin command journal. Ephemeral preparation is consumed by its
-- compiled command trigger, never retained as a second credential payload.
CREATE TABLE public.stewardship_delivery_resolution (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    actor_id uuid,
    correlation_id uuid NOT NULL,
    message_id uuid NOT NULL,
    expected_version bigint NOT NULL CHECK(expected_version>=0),
    action varchar(16) NOT NULL,
    evidence_note varchar(2000) NOT NULL,
    duplicate_acknowledged boolean NOT NULL,
    previous_task_id uuid,
    retry_task_id uuid,
    preparation jsonb,
    CONSTRAINT delivery_resolution_action CHECK(action::text=ANY(ARRAY[
        'note'::varchar::text,'accept'::varchar::text,'resend'::varchar::text,
        'retry_failed'::varchar::text,'retry_unsent'::varchar::text,
        'confirm_unsent'::varchar::text])),
    CONSTRAINT delivery_resolution_version CHECK(expected_version>0),
    CONSTRAINT delivery_resolution_scrubbed CHECK(preparation IS NULL)
);
CREATE INDEX delivery_resolution_history ON public.stewardship_delivery_resolution(message_id,created_at);
CREATE INDEX delivery_resolution_correlation ON public.stewardship_delivery_resolution(correlation_id);
CREATE TRIGGER delivery_resolution_immutable BEFORE UPDATE OR DELETE ON public.stewardship_delivery_resolution
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_recipient_immutable_v1();

-- This is an additional predicate inside the occurrence's existing guarded
-- transition, not a general update entry point. Web has no occurrence UPDATE.
-- Each Admin outcome of an unknown delivery pairs one occurrence state with
-- the exact outbox event its resolution command just recorded.
CREATE FUNCTION public.stewardship_delivery_resolution_edge_v1(previous jsonb, proposed jsonb)
RETURNS boolean LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    SELECT session_user='pk_stewardship_web'
      AND public.stewardship_export_authorized_v1((proposed->>'actor_id')::uuid,true)
      AND EXISTS (
        SELECT 1 FROM public.stewardship_outbox_message m
        JOIN public.stewardship_outbox_event e ON e.message_id=m.id
        JOIN public.stewardship_task_run t ON t.id=(previous->>'task_id')::uuid
        WHERE m.id=(previous->>'outbox_id')::uuid AND m.semantic_key=(previous->>'id')::uuid
          AND t.root_id=m.task_id AND t.domain_request_id=m.id
          AND t.state='failed' AND t.task_type='outbox_delivery'
          AND e.command_id=(proposed->>'correlation_id')::uuid
          AND e.actor_id=(proposed->>'actor_id')::uuid AND e.previous_state='delivery_unknown'
          AND ((proposed->>'state'='succeeded' AND m.state='delivered'
                  AND e.action='accept' AND e.reason='admin_external_acceptance')
            OR (proposed->>'state'='failed' AND m.state='permanent_failure'
                  AND e.action='fail_unaccepted' AND e.reason='admin_confirmed_unsent')
            OR (proposed->>'state'='pending' AND m.state='pending'
                  AND e.action='authorize_resend' AND e.reason='admin_resend')))
$$;

-- Resolution admission, never a send gate. A pause fences retries of failed or
-- unsent mail, but not the resend of an unknown delivery: resume refuses while
-- any delivery is unknown, so fencing it too would deadlock the pause. The
-- resent message returns to pending, where the pause hold keeps it unsent.
CREATE FUNCTION public.stewardship_delivery_retry_admitted_v1(message uuid)
RETURNS boolean LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    WITH resolving AS (SELECT EXISTS(SELECT 1 FROM public.stewardship_outbox_message
        WHERE id=message AND state='delivery_unknown') AS unknown)
    SELECT public.stewardship_receipt_dispatch_live_v1(message,resolving.unknown)
      OR public.stewardship_daily_dispatch_live_v1(message,resolving.unknown)
      OR public.stewardship_weekly_dispatch_live_v1(message,resolving.unknown)
      -- A report email (#1786) retries as its dispatch would send it.
      OR public.stewardship_report_email_dispatch_live_v1(message,resolving.unknown) OR EXISTS (
        SELECT 1 FROM public.stewardship_outbox_message m
        JOIN public.stewardship_schedule_occurrence o ON o.id=m.semantic_key AND o.outbox_id=m.id
        JOIN public.stewardship_schedule_definition d ON d.id=o.definition_id AND d.current_revision_id=o.revision_id
        JOIN public.stewardship_campaign c ON c.id=m.campaign_id
        JOIN public.stewardship_campaign_configuration p ON p.id=c.active_configuration_id
        JOIN public.stewardship_system_configuration r ON r.current_campaign_id=c.id
        JOIN public.stewardship_campaign_credentials k ON k.campaign_id=c.id
        JOIN public.stewardship_source_current cur ON cur.snapshot_id=k.source_snapshot_id AND cur.generation=k.source_generation
        JOIN public.stewardship_family_campaign f ON f.id=m.family_id AND f.campaign_id=c.id
        WHERE m.id=message AND r.mode=m.mode AND NOT k.population_dirty
          AND f.active AND f.email_eligible AND f.email_deliverable AND f.source_generation=cur.generation
          AND p.starts_at<=public.stewardship_campaign_now_v1() AND p.ends_at>public.stewardship_campaign_now_v1()
          AND public.stewardship_export_admitted_v1(c.id,true)
          AND ((m.mode='production' AND o.production_cycle=c.production_cycle AND c.state IN ('scheduled','active') AND (NOT c.delivery_paused OR resolving.unknown) AND f.effective_submission_id IS NULL)
            OR (m.mode='testing' AND c.state='draft' AND k.rehearsal_epoch_id=m.rehearsal_epoch_id
              AND EXISTS(SELECT 1 FROM public.stewardship_rehearsal_epoch e WHERE e.id=k.rehearsal_epoch_id AND e.state='active')
              AND NOT EXISTS(SELECT 1 FROM public.stewardship_submission s WHERE s.family_id=f.id AND s.mode='test' AND s.rehearsal_epoch_id=k.rehearsal_epoch_id)))
          AND NOT EXISTS(SELECT 1 FROM public.stewardship_activation_catchup WHERE campaign_id=c.id AND completed_at IS NULL)
          AND NOT EXISTS(SELECT 1 FROM public.stewardship_schedule_fulfillment s WHERE s.definition_id=o.definition_id AND s.mode=o.mode AND s.target=o.target AND s.slot=o.slot)
          AND NOT EXISTS(SELECT 1 FROM public.stewardship_restore_delivery_hold h WHERE h.definition_id=o.definition_id AND h.mode=o.mode AND h.target=o.target AND h.slot=o.slot AND h.state IN ('unreviewed','assumed_delivered')))
    FROM resolving
$$;

-- Only the non-callable command trigger can use this owner-rights preparation
-- helper. A current rerender plus fresh retained token references is mandatory.
CREATE FUNCTION public.stewardship_delivery_retry_render_v1(message uuid, preparation jsonb, actor uuid, command uuid)
RETURNS uuid LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE m public.stewardship_outbox_message%ROWTYPE; configuration uuid; revision uuid;
    content jsonb:=preparation->'render'; sealed jsonb:=preparation->'sealed'; rendering uuid:=gen_random_uuid();
BEGIN
    SELECT * INTO m FROM public.stewardship_outbox_message WHERE id=message;
    SELECT active_configuration_id INTO configuration FROM public.stewardship_system_configuration;
    SELECT revision_id INTO revision FROM public.stewardship_schedule_occurrence WHERE id=m.semantic_key;
    IF public.stewardship_delivery_retry_admitted_v1(message) IS NOT TRUE
       OR jsonb_typeof(preparation) IS DISTINCT FROM 'object'
       OR (m.purpose='receipt' AND preparation IS DISTINCT FROM '{"receipt":true}'::jsonb)
       OR (m.purpose='daily_digest' AND preparation IS DISTINCT FROM '{"daily_digest":true}'::jsonb)
       OR (m.purpose='weekly_digest' AND preparation IS DISTINCT FROM '{"weekly_digest":true}'::jsonb)
       OR (m.purpose='admin_report' AND preparation IS DISTINCT FROM '{"admin_report":true}'::jsonb)
       OR (m.purpose NOT IN ('receipt','daily_digest','weekly_digest','admin_report') AND (preparation-ARRAY['render','sealed']<>'{}'::jsonb
         OR jsonb_typeof(content) IS DISTINCT FROM 'object'
         OR jsonb_typeof(sealed) IS DISTINCT FROM 'object'
         OR public.stewardship_family_mail_render_admitted_v1(content,m.family_id,configuration,revision,m.mode) IS NOT TRUE
         OR sealed->>'sealed_substitutions' IS NULL OR sealed->>'sealed_key_id' IS NULL
         -- A rehearsal-namespace message (before #205) can never be retried.
         OR m.credential_namespace<>'production'
         OR NOT EXISTS (
           SELECT 1 FROM public.stewardship_campaign c
           JOIN public.stewardship_family_token_generation g ON g.id=c.active_token_generation_id
           JOIN public.stewardship_credential_deployment d ON d.family_link_epoch=g.credential_epoch
           WHERE c.id=m.campaign_id AND g.id=(sealed->>'token_generation_id')::uuid
             AND g.state='active' AND g.credential_epoch=(sealed->>'credential_epoch_id')::uuid)))
    THEN RAISE EXCEPTION 'Retry requires fresh scoped preparation' USING ERRCODE='23514'; END IF;
    IF m.purpose='receipt' THEN
        content:=public.stewardship_receipt_seed_v1(m.family_id,configuration,m.mode);
    ELSIF m.purpose='daily_digest' THEN
        content:=public.stewardship_daily_digest_seed_v1(m.id,configuration);
    ELSIF m.purpose='weekly_digest' THEN
        content:=public.stewardship_weekly_digest_seed_v1(m.id,configuration);
    ELSIF m.purpose='admin_report' THEN
        content:=public.stewardship_report_email_seed_v1(m.id,configuration);
    END IF;
    INSERT INTO public.stewardship_outbox_render
        (id,actor_id,correlation_id,message_id,configuration_id,template_id,sender,reply_to,
         intended_recipients,routed_recipients,subject,html,text,payload_digest)
    VALUES(rendering,actor,command,m.id,configuration,(content->>'template_id')::uuid,
        content->>'sender',content->>'reply_to',content->'intended_recipients',content->'routed_recipients',
        content->>'subject',content->>'html',content->>'text',content->>'payload_digest');
    RETURN rendering;
END $$;
REVOKE ALL ON FUNCTION public.stewardship_delivery_retry_render_v1(uuid,jsonb,uuid,uuid) FROM PUBLIC;

CREATE FUNCTION public.stewardship_delivery_resolution_guard_v1() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE m public.stewardship_outbox_message%ROWTYPE;
    o public.stewardship_schedule_occurrence%ROWTYPE;
    latest public.stewardship_task_run%ROWTYPE;
    rendering uuid; sealed jsonb; proof text; command_hash text; replacement uuid; next_action text;
BEGIN
    PERFORM pg_advisory_xact_lock(736220,1);
    SELECT * INTO m FROM public.stewardship_outbox_message WHERE id=NEW.message_id;
    PERFORM 1 FROM public.stewardship_task_run WHERE id=m.task_id FOR UPDATE;
    SELECT * INTO m FROM public.stewardship_outbox_message WHERE id=NEW.message_id FOR UPDATE;
    SELECT * INTO o FROM public.stewardship_schedule_occurrence WHERE id=m.semantic_key FOR UPDATE;
    IF session_user<>'pk_stewardship_web'
       OR NOT public.stewardship_export_authorized_v1(NEW.actor_id,true)
       OR m.id IS NULL OR m.purpose NOT IN ('initial','reminder','receipt','family_test','daily_digest','weekly_digest','admin_report','admin_report_test','operational','security_event','leader_email')
       OR NEW.expected_version<>m.version OR NEW.correlation_id<>NEW.id
       OR btrim(NEW.evidence_note)=''
       OR (m.purpose NOT IN ('receipt','family_test','daily_digest','weekly_digest','admin_report','admin_report_test','operational','security_event','leader_email') AND o.outbox_id IS DISTINCT FROM m.id)
       OR (m.purpose='daily_digest' AND NOT EXISTS (
           SELECT 1 FROM public.stewardship_daily_digest_recipient recipient
           JOIN public.stewardship_daily_digest_ready ready ON ready.id=recipient.ready_id
           JOIN public.stewardship_daily_digest_snapshot snapshot ON snapshot.id=ready.snapshot_id
           JOIN public.stewardship_daily_digest_preparation preparation ON preparation.id=snapshot.preparation_id
           WHERE recipient.outbox_id=m.id AND recipient.id=m.semantic_key
             AND preparation.campaign_id=m.campaign_id AND preparation.mode=m.mode
             AND m.family_id IS NULL AND m.credential_namespace='none'))
       OR (m.purpose='weekly_digest' AND NOT EXISTS (
           SELECT 1 FROM public.stewardship_weekly_digest_recipient recipient
           JOIN public.stewardship_weekly_digest_snapshot snapshot ON snapshot.id=recipient.snapshot_id
           JOIN public.stewardship_weekly_digest_preparation preparation ON preparation.id=snapshot.preparation_id
           WHERE recipient.outbox_id=m.id AND recipient.id=m.semantic_key
             AND preparation.campaign_id=m.campaign_id AND preparation.mode=m.mode
             AND m.family_id IS NULL AND m.credential_namespace='none'))
       -- A report email (#1786): one recipient of its send's frozen cohort.
       OR (m.purpose='admin_report' AND NOT EXISTS (
           SELECT 1 FROM public.stewardship_report_email_recipient recipient
           JOIN public.stewardship_report_email_snapshot snapshot ON snapshot.id=recipient.snapshot_id
           JOIN public.stewardship_report_email_preparation preparation ON preparation.id=snapshot.preparation_id
           WHERE recipient.outbox_id=m.id AND recipient.id=m.semantic_key
             AND preparation.campaign_id=m.campaign_id AND preparation.mode=m.mode
             AND m.family_id IS NULL AND m.credential_namespace='none'))
       OR (m.purpose='receipt' AND NOT EXISTS (
           SELECT 1 FROM public.stewardship_submission_receipt receipt
           JOIN public.stewardship_submission s ON s.id=receipt.submission_id
           WHERE receipt.outbox_id=m.id AND s.id=m.semantic_key
             AND s.family_id=m.family_id AND s.campaign_id=m.campaign_id))
       OR (m.purpose='family_test' AND NOT EXISTS (
           SELECT 1 FROM public.stewardship_family_mail_test ticket
           WHERE ticket.outbox_id=m.id AND ticket.id=m.semantic_key
             AND ticket.campaign_id=m.campaign_id AND ticket.state='prepared'))
       -- Send a test to me (#2036): one Administrator's own test of a report.
       OR (m.purpose='admin_report_test' AND NOT EXISTS (
           SELECT 1 FROM public.stewardship_report_email_test test
           WHERE test.id=m.semantic_key AND test.campaign_id=m.campaign_id
             AND test.mode=m.mode AND m.family_id IS NULL AND m.credential_namespace='none'))
       -- A chosen-Family test, and a report email test, is settled from
       -- evidence only; it is never resent or retried, so an unknown test
       -- cannot block Testing cleanup (or the next test) forever.
       OR (m.purpose IN ('family_test','admin_report_test') AND NEW.action NOT IN ('note','accept','confirm_unsent'))
       -- An operational or security notice to the Administrators (#2295)
       -- belongs to no campaign and is never sent again: it takes only a
       -- note or the evidence answers, admitted while the deployment has an
       -- active configuration and no restore under review (the part of the
       -- export admission that names no campaign). It is never an
       -- occurrence or fulfillment.
       OR (m.purpose IN ('operational','security_event') AND (
           NEW.action NOT IN ('note','accept','confirm_unsent')
           OR m.family_id IS NOT NULL OR m.campaign_id IS NOT NULL OR m.routing<>'operational'
           OR NOT EXISTS(SELECT 1 FROM public.stewardship_system_configuration r
               WHERE r.active_configuration_id IS NOT NULL AND NOT r.restore_review_required)))
       -- A Ministry leader email (#2300) belongs to no campaign either and
       -- is never sent again from here (applying the Email Ministry leaders
       -- review again sends a new one): it takes only a note or the
       -- evidence answers, under the notices' admission, and must be the
       -- Family-less, campaign-less message of one leader email recipient
       -- it always is. It is never an occurrence or fulfillment.
       OR (m.purpose='leader_email' AND (
           NEW.action NOT IN ('note','accept','confirm_unsent')
           OR m.family_id IS NOT NULL OR m.campaign_id IS NOT NULL
           OR NOT EXISTS(SELECT 1 FROM public.stewardship_leader_email_recipient leader
               WHERE leader.outbox_id=m.id)
           OR NOT EXISTS(SELECT 1 FROM public.stewardship_system_configuration r
               WHERE r.active_configuration_id IS NOT NULL AND NOT r.restore_review_required)))
       OR (m.purpose NOT IN ('operational','security_event','leader_email')
           AND NOT public.stewardship_export_admitted_v1(m.campaign_id,true))
       OR EXISTS(SELECT 1 FROM public.stewardship_campaign WHERE id=m.campaign_id AND state='archived')
       OR NEW.duplicate_acknowledged IS DISTINCT FROM (NEW.action='resend')
    THEN RAISE EXCEPTION 'Delivery resolution lacks current exact Admin authority'
        USING ERRCODE='23514'; END IF;
    proof:=encode(sha256(convert_to(NEW.evidence_note,'UTF8')),'hex');
    command_hash:=encode(sha256(convert_to(NEW.id::text||':'||NEW.action||':'||proof,'UTF8')),'hex');
    IF NEW.action='note' THEN
        IF NEW.previous_task_id IS NOT NULL OR NEW.retry_task_id IS NOT NULL OR NEW.preparation IS NOT NULL
        THEN RAISE EXCEPTION 'A note cannot change execution' USING ERRCODE='23514'; END IF;
    ELSE
        SELECT * INTO latest FROM public.stewardship_task_run WHERE id=NEW.previous_task_id;
        IF latest.id IS NULL OR latest.root_id<>m.task_id OR latest.state<>'failed'
           OR latest.task_type<>'outbox_delivery' OR latest.domain_request_id<>m.id
        THEN RAISE EXCEPTION 'Resolution requires drained failed execution' USING ERRCODE='23514'; END IF;
        IF NEW.action IN ('accept','confirm_unsent') THEN
            -- Both settle the current unknown attempt from external evidence
            -- alone. Neither sends, so neither consults the resend admission:
            -- they stay available while paused, after the Family submitted or
            -- lost eligibility, and on a campaign closed while paused.
            IF m.state<>'delivery_unknown' OR NEW.preparation IS NOT NULL OR NEW.retry_task_id IS NOT NULL
               OR EXISTS(SELECT 1 FROM public.stewardship_task_run WHERE root_id=m.task_id AND retry_sequence>latest.retry_sequence)
            THEN RAISE EXCEPTION 'Resolution requires the current unresolved attempt' USING ERRCODE='23514'; END IF;
            -- confirm_unsent reuses the dispatcher's definitive non-acceptance
            -- edge (fail_unaccepted to permanent_failure), so every consumer
            -- treats it as the terminal failure it is. A distinct reason keeps
            -- it apart from a provider refusal: no recipient is suppressed.
            -- An Admin report's cohort counts this failure as settled while
            -- its recipient is not an Administrator (see the digest
            -- completion proofs), as it does any provider permanent failure.
            UPDATE public.stewardship_outbox_message SET
                state=CASE WHEN NEW.action='accept' THEN 'delivered' ELSE 'permanent_failure' END,
                action=CASE WHEN NEW.action='accept' THEN 'accept' ELSE 'fail_unaccepted' END,
                command_id=NEW.id,command_digest=command_hash,evidence_note=NEW.evidence_note,
                evidence_digest=proof,provider_key_digest='',provider_message_digest='',
                reason=CASE WHEN NEW.action='accept' THEN 'admin_external_acceptance'
                    ELSE 'admin_confirmed_unsent' END,
                finished_at=statement_timestamp(),
                sealed_substitutions=NULL,sealed_key_id=NULL,pause_hold_id=NULL,
                actor_id=NEW.actor_id,correlation_id=NEW.id,version=version+1 WHERE id=m.id;
            IF m.purpose NOT IN ('receipt','family_test','daily_digest','weekly_digest','admin_report','admin_report_test','operational','security_event','leader_email') THEN
                IF NEW.action='accept' THEN
                    UPDATE public.stewardship_schedule_occurrence SET state='succeeded',reason='recovery_complete',
                        actor_id=NEW.actor_id,correlation_id=NEW.id,version=version+1 WHERE id=o.id;
                    INSERT INTO public.stewardship_schedule_fulfillment
                        (id,actor_id,correlation_id,definition_id,mode,target,slot,disposition,occurrence_id)
                    VALUES(gen_random_uuid(),NEW.actor_id,NEW.id,o.definition_id,o.mode,o.target,o.slot,'delivered',o.id);
                ELSE
                    -- Failed only after definitive non-acceptance, like a provider
                    -- permanent failure: no fulfillment, and retry_failed may later
                    -- reopen it under the ordinary resend admission.
                    UPDATE public.stewardship_schedule_occurrence SET state='failed',reason='recovery_fail',
                        actor_id=NEW.actor_id,correlation_id=NEW.id,version=version+1 WHERE id=o.id;
                END IF;
            END IF;
        ELSE
            IF NEW.action NOT IN ('resend','retry_failed','retry_unsent')
               OR (NEW.action='resend' AND m.state<>'delivery_unknown')
               OR (NEW.action='retry_failed' AND m.state<>'permanent_failure')
               OR (NEW.action='retry_unsent' AND m.state NOT IN ('pending','retry_wait'))
               OR NOT EXISTS(SELECT 1 FROM public.stewardship_task_run t
                   WHERE t.id=NEW.retry_task_id AND t.parent_id=latest.id AND t.root_id=m.task_id
                     AND t.retry_command_id=NEW.id AND t.initiated_by_id=NEW.actor_id
                     AND t.state='queued' AND t.task_type='outbox_delivery' AND t.domain_request_id=m.id)
               OR EXISTS(SELECT 1 FROM public.stewardship_task_run t
                   WHERE t.root_id=m.task_id AND t.retry_sequence>latest.retry_sequence AND t.id<>NEW.retry_task_id)
            THEN RAISE EXCEPTION 'Retry requires the exact new linked execution' USING ERRCODE='23514'; END IF;
            -- Render, and so admit, before the resend below leaves delivery_unknown:
            -- the admission's pause exception reads the message's current state.
            rendering:=public.stewardship_delivery_retry_render_v1(m.id,NEW.preparation,NEW.actor_id,NEW.id);
            sealed:=NEW.preparation->'sealed';
            -- Resend records two separate facts: explicit duplicate-risk intent,
            -- then current preparation. The first event retains NEW.id for the
            -- occurrence recovery proof. Preparation gets a different command
            -- ID to preserve outbox_command_once; message version advances twice.
            IF NEW.action='resend' THEN
                UPDATE public.stewardship_outbox_message SET state='pending',action='authorize_resend',
                    command_id=NEW.id,command_digest=command_hash,evidence_note=NEW.evidence_note,
                    evidence_digest=proof,provider_key_digest='',provider_message_digest='',reason='admin_resend',
                    actor_id=NEW.actor_id,correlation_id=NEW.id,version=version+1 WHERE id=m.id;
            END IF;
            replacement:=CASE WHEN NEW.action='resend' THEN gen_random_uuid() ELSE NEW.id END;
            next_action:=CASE WHEN NEW.action='retry_failed' THEN 'retry_failed' ELSE 'prepared' END;
            UPDATE public.stewardship_outbox_message SET
                state=CASE WHEN NEW.action='retry_failed' THEN 'pending' ELSE state END,
                action=next_action,command_id=replacement,command_digest=command_hash,
                evidence_note=NEW.evidence_note,evidence_digest=proof,reason='admin_'||NEW.action,
                provider_key_digest='',provider_message_digest='',
                render_id=rendering,sealed_substitutions=sealed->>'sealed_substitutions',
                sealed_key_id=sealed->>'sealed_key_id',token_generation_id=(sealed->>'token_generation_id')::uuid,
                credential_epoch_id=(sealed->>'credential_epoch_id')::uuid,finished_at=NULL,
                actor_id=NEW.actor_id,correlation_id=NEW.id,version=version+1 WHERE id=m.id;
            IF o.state IN ('failed','delivery_unknown') THEN
                UPDATE public.stewardship_schedule_occurrence SET state='pending',reason='recovery_retry',
                    retry_command_id=NEW.id,actor_id=NEW.actor_id,correlation_id=NEW.id,version=version+1 WHERE id=o.id;
            END IF;
        END IF;
    END IF;
    INSERT INTO public.stewardship_audit_event(id,actor_id,correlation_id,event_type,subject_id,campaign_reference)
    VALUES(gen_random_uuid(),NEW.actor_id,NEW.id,'delivery_resolution_'||NEW.action,NEW.id,m.campaign_id);
    NEW.preparation:=NULL;
    RETURN NEW;
END $$;
CREATE TRIGGER delivery_resolution_command BEFORE INSERT ON public.stewardship_delivery_resolution
    FOR EACH ROW EXECUTE FUNCTION public.stewardship_delivery_resolution_guard_v1();
REVOKE ALL ON FUNCTION public.stewardship_delivery_resolution_guard_v1() FROM PUBLIC;
