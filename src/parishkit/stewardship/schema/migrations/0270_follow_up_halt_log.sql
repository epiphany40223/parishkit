-- Frozen forward migration file 0270 (the repository-wide file sequence,
-- assigned centrally): the log entry for a halt that a follow-up met (#3868).
--
-- This file is installed by its Django migration in the jobs app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- A fault that waiting can't fix halts all Family email. When an ordinary
-- email meets it, stewardship_mail_health_result_v1 writes a CRITICAL
-- mail_provider_failed entry from the stored outbox event. An address
-- follow-up (0077) stores its outcome in its own row and no such event, so
-- such a halt had no entry. This file adds:
--   stewardship_follow_up_halt_log_v1    new: writes the same entry when a
--                                        follow-up ends with the reason
--                                        family_mail_halted
--   stewardship_follow_up_halt_log       new: its trigger, AFTER UPDATE of
--                                        stewardship_outbox_address_retry
-- Nothing that exists is replaced.
--
-- One entry for one halt: a follow-up ends once and never changes after that
-- (0077's guard), and the entry commits with that end or not at all. The entry
-- holds what the ordinary one does: closed words, a count, and the IDs of the
-- email and of the follow-up's task; no address, name or provider text.
--
-- The function is SECURITY DEFINER, as the ordinary one is, so mail dispatch
-- gains no right to write or read the log. This file grants nothing. No row is
-- read or written here: a halt from before the upgrade gets no entry, and its
-- alert, if it opened one, goes on as it was.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

CREATE FUNCTION public.stewardship_follow_up_halt_log_v1() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    INSERT INTO public.stewardship_operational_log
        (id,actor_id,correlation_id,level,event,schema,context)
    VALUES(gen_random_uuid(),NEW.actor_id,NEW.correlation_id,'CRITICAL',
        'mail_provider_failed','failure',jsonb_strip_nulls(jsonb_build_object(
            'failure','smtp_systemic','count',1,
            'task_id',NEW.task_id,'message_id',NEW.message_id,
            'reason','smtp_'||(NEW.outcome->>'status'))));
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION public.stewardship_follow_up_halt_log_v1() FROM PUBLIC;
CREATE TRIGGER stewardship_follow_up_halt_log AFTER UPDATE ON public.stewardship_outbox_address_retry
FOR EACH ROW WHEN (OLD.finished_at IS NULL AND NEW.finished_at IS NOT NULL AND NEW.reason='family_mail_halted')
EXECUTE FUNCTION public.stewardship_follow_up_halt_log_v1();

-- Refuse to commit unless the function (the rights of the log's
-- owner, a fixed search_path, no PUBLIC EXECUTE) and its trigger are installed as declared. A
-- missing function is checked first, on its own, because the casts below would
-- otherwise fail with their own error.
DO $check$
BEGIN
    IF to_regprocedure('public.stewardship_follow_up_halt_log_v1()') IS NULL THEN
        RAISE EXCEPTION 'Migration 0270: the log function is not installed';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_proc p
        WHERE p.oid='public.stewardship_follow_up_halt_log_v1()'::regprocedure
          AND p.prosecdef
          AND p.proowner=(SELECT relowner FROM pg_class
              WHERE oid='public.stewardship_operational_log'::regclass)
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND p.prosrc LIKE '%''mail_provider_failed'',''failure''%'
          AND p.prosrc LIKE '%''failure'',''smtp_systemic'',''count'',1,%'
          AND p.prosrc LIKE '%''task_id'',NEW.task_id,''message_id'',NEW.message_id,%')
       OR has_function_privilege('public','public.stewardship_follow_up_halt_log_v1()','EXECUTE') THEN
        RAISE EXCEPTION 'Migration 0270: the log function is not the one this file installs';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_trigger t
        WHERE t.tgrelid='public.stewardship_outbox_address_retry'::regclass
          AND t.tgname='stewardship_follow_up_halt_log' AND t.tgenabled='O'
          AND t.tgfoid='public.stewardship_follow_up_halt_log_v1()'::regprocedure
          AND t.tgtype=17
          AND pg_get_triggerdef(t.oid) LIKE '%old.finished_at IS NULL%'
          AND pg_get_triggerdef(t.oid) LIKE '%new.finished_at IS NOT NULL%'
          AND pg_get_triggerdef(t.oid) LIKE '%new.reason%''family_mail_halted''%') THEN
        RAISE EXCEPTION 'Migration 0270: the log trigger was not created';
    END IF;
END
$check$;
