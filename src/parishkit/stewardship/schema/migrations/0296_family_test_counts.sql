-- Frozen forward migration file 0296 (the repository-wide file sequence): a
-- test email made for a real Family counts for go-live (#4168; admin-portal
-- spec "Preview and test email"). This file is installed by the Django
-- migration that names it in FROZEN_SQL and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and checks
-- that its copy of the replaced function equals the fresh-install baseline's
-- (schema/go_live.sql). Reversing needs its own forward migration.
--
-- While a campaign is tested, Preview and test email offers one kind of test: an
-- invitation or reminder as real Families get it, sent to the Testing recipient.
-- Start go-live asked only for an accepted sample (stewardship_campaign_mail_test):
--
--   stewardship_go_live_admin_v1  Start go-live takes either. The sample's
--                                 condition stays, so one that counts goes on
--                                 counting. A Family test counts by the same
--                                 rule: delivered, of an email that a current
--                                 invitation or reminder schedule sends, made
--                                 under the applied configuration (and so with
--                                 its Google Workspace key) and since the last
--                                 Cancel go-live
--
-- accounts/campaign_mail.py has the same rule for the pages. Everything else in
-- the function is 0210's. CREATE OR REPLACE keeps its owner, grants and triggers;
-- it is and stays SECURITY INVOKER. No table, row or grant changes, and the file
-- runs again whole. It ends with a DO block that refuses to commit unless the new
-- definition is installed and the rest is unchanged.

SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The function's grants before the replacement, compared in the DO block. A
-- transaction-local setting holds them: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0296_acl', (
    SELECT p.proowner::regrole::text||'='||coalesce(p.proacl::text,'default')
    FROM pg_proc p WHERE p.oid='public.stewardship_go_live_admin_v1()'::regprocedure), true);

CREATE OR REPLACE FUNCTION public.stewardship_go_live_admin_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp AS $$
DECLARE campaign_uuid uuid;
BEGIN
    IF pg_has_role(current_user,(SELECT nspowner FROM pg_namespace
            WHERE nspname='public'),'USAGE') THEN
        RETURN NEW;
    END IF;
    IF current_user<>'pk_stewardship_web' THEN
        -- The existing runtime-command trigger admits only fenced worker
        -- updates; it does not admit creating Admin intent.
        IF TG_OP='UPDATE' THEN RETURN NEW; END IF;
        RAISE EXCEPTION 'Go-live intent requires its Admin web owner' USING ERRCODE='42501';
    END IF;
    IF TG_TABLE_NAME='stewardship_production_request' THEN
        campaign_uuid := NEW.campaign_id;
        IF TG_OP='UPDATE' AND NEW.action NOT IN ('cancel','retry_failed') THEN
            RAISE EXCEPTION 'Web may only cancel or retry cleanup' USING ERRCODE='42501';
        END IF;
    ELSE
        SELECT campaign_id INTO campaign_uuid FROM public.stewardship_production_request
            WHERE id=NEW.request_id;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
          AND classid=736220 AND objid=1 AND objsubid=2 AND mode='ExclusiveLock' AND granted)
       OR NOT EXISTS (
        SELECT 1 FROM public.stewardship_system_configuration runtime
        JOIN public.stewardship_campaign campaign ON campaign.id=runtime.current_campaign_id
        JOIN public.stewardship_portal_user actor ON actor.id=NEW.actor_id AND NOT actor.disabled
        JOIN public.stewardship_address_rule rule ON rule.configuration_id=runtime.active_configuration_id
            AND rule.email=actor.email AND rule.roles OPERATOR(pg_catalog.@>) '["administrator"]'::jsonb
        JOIN public.stewardship_portal_session login ON login.principal_id=actor.id
            AND login.revoked_at IS NULL AND login.expires_at>clock_timestamp()
            AND login.last_activity_at>clock_timestamp()-interval '60 minutes'
        WHERE campaign.id=campaign_uuid AND campaign.state='draft'
            AND runtime.mode='testing' AND NOT runtime.restore_review_required
            AND NOT EXISTS (SELECT 1 FROM public.stewardship_campaign_work_gate
                WHERE state IN ('preparing','running'))
    ) THEN
        RAISE EXCEPTION 'Go-live command requires current Admin scope' USING ERRCODE='23514';
    END IF;
    IF TG_TABLE_NAME='stewardship_production_request' AND TG_OP='INSERT' THEN
        -- Start go-live waits for Testing email to be resumed (#531), so the
        -- campaign never enters Production paused; the go-live gate then
        -- refuses a new pause until go-live is stopped or done.
        IF EXISTS (SELECT 1 FROM public.stewardship_campaign
                   WHERE id=campaign_uuid AND delivery_paused) THEN
            RAISE EXCEPTION 'Go-live requires Testing email to be resumed first' USING ERRCODE='23514';
        END IF;
        IF NEW.initiated_by_id IS DISTINCT FROM NEW.actor_id
           OR NOT EXISTS (
            SELECT 1 FROM public.stewardship_portal_session
            WHERE principal_id=NEW.actor_id AND revoked_at IS NULL
                AND authenticated_at=NEW.reauthenticated_at AND expires_at>clock_timestamp()
                AND last_activity_at>clock_timestamp()-interval '60 minutes'
        ) OR (NOT EXISTS (
            SELECT 1 FROM public.stewardship_system_configuration runtime
            JOIN public.stewardship_campaign_mail_test mail
                ON mail.configuration_id=runtime.active_configuration_id
                AND mail.campaign_id=runtime.current_campaign_id AND mail.state='accepted'
            JOIN public.stewardship_content_version content ON content.id=mail.template_id
            JOIN public.stewardship_schedule_revision revision
                ON revision.values->>'template_version'=content.record_id::text
                AND revision.campaign_id=mail.campaign_id
            JOIN public.stewardship_schedule_definition definition
                ON definition.current_revision_id=revision.id
                AND definition.kind IN ('initial','reminder')
            JOIN public.stewardship_applied_integration workspace
                ON workspace.configuration_id=runtime.active_configuration_id
                AND workspace.kind='google_workspace'
                AND workspace.credential_fingerprint=mail.fingerprint
            WHERE runtime.active_configuration_id=NEW.configuration_id
                AND runtime.current_campaign_id=campaign_uuid
                AND NOT EXISTS (
                    SELECT 1 FROM public.stewardship_production_withdrawal withdrawal
                    JOIN public.stewardship_production_confirmation confirmation ON confirmation.id=withdrawal.confirmation_id
                    JOIN public.stewardship_production_request prior ON prior.id=confirmation.request_id
                    WHERE prior.campaign_id=campaign_uuid AND withdrawal.created_at>=mail.created_at
                )
        ) AND NOT EXISTS (
            -- A test made for a real Family proves the same (#4168): its email
            -- was delivered to the Testing recipient. The configuration names
            -- the Google Workspace key too, so the same one means the same key.
            SELECT 1 FROM public.stewardship_system_configuration runtime
            JOIN public.stewardship_family_mail_test ticket
                ON ticket.configuration_id=runtime.active_configuration_id
                AND ticket.campaign_id=runtime.current_campaign_id AND ticket.state='prepared'
            JOIN public.stewardship_outbox_message message ON message.id=ticket.outbox_id
                AND message.campaign_id=ticket.campaign_id AND message.purpose='family_test'
                AND message.mode='testing' AND message.state='delivered'
            JOIN public.stewardship_content_version content ON content.id=ticket.template_id
            JOIN public.stewardship_schedule_revision revision
                ON revision.values->>'template_version'=content.record_id::text
                AND revision.campaign_id=ticket.campaign_id
            JOIN public.stewardship_schedule_definition definition
                ON definition.current_revision_id=revision.id
                AND definition.kind IN ('initial','reminder')
            WHERE runtime.active_configuration_id=NEW.configuration_id
                AND runtime.current_campaign_id=campaign_uuid
                AND NOT EXISTS (
                    SELECT 1 FROM public.stewardship_production_withdrawal withdrawal
                    JOIN public.stewardship_production_confirmation confirmation ON confirmation.id=withdrawal.confirmation_id
                    JOIN public.stewardship_production_request prior ON prior.id=confirmation.request_id
                    WHERE prior.campaign_id=campaign_uuid AND withdrawal.created_at>=ticket.created_at
                )
        )) THEN
            RAISE EXCEPTION 'Go-live requires authenticated current Family-test evidence' USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;

-- Refuse to commit unless the new function is installed as declared.
DO $check$
DECLARE
    guard pg_proc%ROWTYPE;
BEGIN
    SELECT * INTO STRICT guard FROM pg_proc
        WHERE oid='public.stewardship_go_live_admin_v1()'::regprocedure;
    -- Either test counts: the Family test, by each part of its rule, and the
    -- sample; and Start still waits for Testing email to be resumed (#531).
    IF position('stewardship_family_mail_test ticket' IN guard.prosrc)=0
        OR position('message.purpose=''family_test''' IN guard.prosrc)=0
        OR position('message.state=''delivered''' IN guard.prosrc)=0
        OR position('withdrawal.created_at>=ticket.created_at' IN guard.prosrc)=0
        OR position('stewardship_campaign_mail_test mail' IN guard.prosrc)=0
        OR position('withdrawal.created_at>=mail.created_at' IN guard.prosrc)=0
        OR position('resumed first' IN guard.prosrc)=0 THEN
        RAISE EXCEPTION 'Migration 0296:stewardship_go_live_admin_v1 was not replaced';
    END IF;
    IF guard.prosecdef
        OR guard.proconfig IS DISTINCT FROM ARRAY['search_path=pg_catalog, public, pg_temp'] THEN
        RAISE EXCEPTION 'Migration 0296:stewardship_go_live_admin_v1 changed its rights or search_path';
    END IF;
    IF (SELECT count(*) FROM pg_trigger t WHERE t.tgfoid=guard.oid
            AND t.tgname='aa_go_live_admin' AND t.tgenabled='O'
            AND t.tgrelid IN ('public.stewardship_production_request'::regclass,
                'public.stewardship_production_cancellation'::regclass))<>2 THEN
        RAISE EXCEPTION 'Migration 0296:the go-live guard is not on its two tables';
    END IF;
    IF current_setting('stewardship.migration_0296_acl', true) IS DISTINCT FROM
        guard.proowner::regrole::text||'='||coalesce(guard.proacl::text,'default') THEN
        RAISE EXCEPTION 'Migration 0296:stewardship_go_live_admin_v1 lost or changed its grants';
    END IF;
END
$check$;
