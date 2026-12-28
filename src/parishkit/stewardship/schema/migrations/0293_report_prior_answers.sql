-- Frozen forward migration file 0293 (the repository-wide file sequence): an earlier
-- report email that a person recorded as not sent counts as not sent (#4128).
--
-- This file is installed by its Django migration in the reports app and must never
-- change once released; tests/stewardship/test_schema_migration_files.py pins its
-- digest. Reversing needs its own forward migration.
--
-- stewardship_report_email_prior_v1, whole from 0164, compares one address of a
-- report send with the report's earlier emails to it. An email that was ever Not
-- sure it arrived and then ended cancelled made the new send wait, also when an
-- Administrator had answered since that it was not sent. Now only an unknown outcome
-- that no person has settled does. A person settles it with "It was not sent":
--   Yes, send it again   authorize_resend, whose form has the reader accept that the
--                        recipient could get a second copy;
--   No                   fail_unaccepted with the reason admin_confirmed_unsent.
-- An answer settles the tries before it: a later try whose outcome is unknown again
-- needs its own. An email that is being sent, is Not sure it arrived or can still be
-- sent holds the new send whatever was answered. Everything else is 0164's, with its
-- two jsonb operators named in full.
--
-- It stays the caller's (not SECURITY DEFINER), and CREATE OR REPLACE keeps its owner
-- and grants; the closing DO block compares them. Every login that runs it may read
-- the columns of the journal that it reads now (runtime_grants).
--
-- No table, row, constraint, trigger or grant changes, and no table is locked.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced function's grants, settings, owner and rights, compared in the DO
-- block. A transaction-local setting holds them: the migration login has no TEMP
-- privilege.
SELECT set_config('stewardship.migration_0293_acl', (
    SELECT coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.provolatile::text
            ||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text
    FROM pg_proc p
    WHERE p.oid='public.stewardship_report_email_prior_v1(uuid,text)'::regprocedure), true);

CREATE OR REPLACE FUNCTION public.stewardship_report_email_prior_v1(snapshot uuid, recipient text)
RETURNS jsonb LANGUAGE sql STABLE SET search_path TO pg_catalog,public,pg_temp AS $$
    WITH desired AS (
        SELECT p.id,p.campaign_id,p.definition_id,p.mode,p.rehearsal_epoch_id,p.covered_slots
        FROM public.stewardship_report_email_snapshot s
        JOIN public.stewardship_report_email_preparation p ON p.id=s.preparation_id
        WHERE s.id=$1 AND jsonb_typeof(p.covered_slots)='array'
          AND jsonb_array_length(p.covered_slots)>0
    ), earlier AS (
        SELECT m.id,m.state,prior.covered_slots,
            o.state IS NULL OR o.state NOT IN ('succeeded','skipped','coalesced') AS reopenable,
            -- Once unknown, and no person has recorded since that it was not sent
            -- (delivery_reads.coverage_undecided reads the same).
            EXISTS(SELECT 1 FROM public.stewardship_outbox_event ev
                WHERE ev.message_id=m.id AND ev.state='delivery_unknown'
                  AND NOT EXISTS(SELECT 1 FROM public.stewardship_outbox_event answer
                    WHERE answer.message_id=m.id AND answer.version>ev.version
                      AND (answer.action='authorize_resend'
                        OR (answer.action='fail_unaccepted'
                            AND answer.reason='admin_confirmed_unsent')))) AS was_unknown,
            -- Read only for a cancelled message, the one kind the guard
            -- admits a decision for, so no other doubt can be voided.
            CASE WHEN m.state='cancelled' THEN
                (SELECT d.decision FROM public.stewardship_report_email_coverage_decision d
                 WHERE d.message_id=m.id) END AS decision
        FROM desired d
        JOIN public.stewardship_report_email_preparation prior
            ON prior.definition_id=d.definition_id AND prior.mode=d.mode
           AND prior.campaign_id=d.campaign_id AND prior.id<>d.id
           AND prior.rehearsal_epoch_id IS NOT DISTINCT FROM d.rehearsal_epoch_id
        JOIN public.stewardship_report_email_snapshot earlier_snapshot
            ON earlier_snapshot.preparation_id=prior.id
        JOIN public.stewardship_report_email_recipient r
            ON r.snapshot_id=earlier_snapshot.id AND r.address=$2
        JOIN public.stewardship_outbox_message m ON m.id=r.outbox_id
        LEFT JOIN public.stewardship_schedule_occurrence o ON o.id=prior.occurrence_id
        WHERE prior.covered_slots OPERATOR(pg_catalog.?|) ARRAY(SELECT jsonb_array_elements_text(d.covered_slots))
    ), judged AS (
        SELECT e.id,e.covered_slots,
            e.state='delivered' OR e.decision IS NOT DISTINCT FROM 'delivered' AS accepted,
            e.state IN ('submitting','delivery_unknown')
              OR (e.was_unknown AND e.decision IS NULL
                  AND e.state NOT IN ('delivered','permanent_failure'))
              OR (e.state IN ('pending','retry_wait','permanent_failure') AND e.reopenable)
              AS doubtful
        FROM earlier e
    )
    SELECT CASE
        WHEN NOT EXISTS(SELECT 1 FROM desired) THEN jsonb_build_object('state','none')
        WHEN NOT EXISTS(SELECT 1 FROM desired d
            CROSS JOIN LATERAL jsonb_array_elements_text(d.covered_slots) wanted(slot)
            WHERE NOT EXISTS(SELECT 1 FROM judged j
                WHERE j.accepted AND j.covered_slots OPERATOR(pg_catalog.?) wanted.slot))
            THEN jsonb_build_object('state','covered','messages',
                (SELECT jsonb_agg(j.id::text ORDER BY j.id::text) FROM judged j
                 WHERE j.accepted))
        WHEN EXISTS(SELECT 1 FROM judged j WHERE j.doubtful)
            THEN jsonb_build_object('state','uncertain','waiting',
                (SELECT jsonb_agg(j.id::text ORDER BY j.id::text) FROM judged j
                 WHERE j.doubtful))
        ELSE jsonb_build_object('state','none') END
$$;

DO $check$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_report_email_prior_v1(uuid,text)')
          AND NOT p.prosecdef AND p.provolatile='s'
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND md5(p.prosrc)='d7bc5a152c31ddfa0df205c204a146e1') THEN
        RAISE EXCEPTION 'Migration 0293: the coverage comparison is not installed as written';
    END IF;
    IF current_setting('stewardship.migration_0293_acl') IS DISTINCT FROM (
        SELECT coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.provolatile::text
            ||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text
        FROM pg_proc p
        WHERE p.oid='public.stewardship_report_email_prior_v1(uuid,text)'::regprocedure) THEN
        RAISE EXCEPTION 'Migration 0293 changed the comparison''s grants, owner or settings';
    END IF;
    -- The recipient guard and the waiting read (0162, 0165) still ask it.
    IF (SELECT count(*) FROM pg_proc p
        WHERE p.oid IN (to_regprocedure('public.stewardship_report_email_recipient_guard_v1()'),
                        to_regprocedure('public.stewardship_report_email_waiting_v1(uuid)'))
          AND strpos(p.prosrc,'stewardship_report_email_prior_v1(')>0)<>2 THEN
        RAISE EXCEPTION 'Migration 0293: the recipient guard or the waiting read no longer reads the comparison';
    END IF;
END
$check$;
