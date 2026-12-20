-- Frozen forward migration file 0261 (the repository-wide file sequence,
-- assigned by the coordinator): the server's own notice of a failed update
-- (#3590).
--
-- This file is installed by its Django migration in the jobs app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- An update that leaves the site down is told to Administrators by a one-off
-- command on mail dispatch's login (pk-stewardship update-notice), since the
-- portal's own alert waits for a site that runs. This file adds:
--   stewardship_update_notice            new: one row per run of the updater,
--                                        by its run ID (model UpdateNotice):
--                                        how the run ended, and how far its
--                                        notice got
--   stewardship_update_notice_guard_v1   new: who may write it, and how
--
-- A row holds no address, text, release or credential, and nothing sends
-- from it: it only keeps one run from being told twice. Nothing that exists
-- is replaced.
--   INSERT: only the mail-dispatch login (the schema owner is not checked),
--     as "sending", or "undelivered" when nothing can be sent.
--   UPDATE: only that login, of the state alone: "sending" ends as "sent",
--     "undelivered" or "unknown" (something may have arrived). "sent" is
--     final. An "undelivered" run may be tried again at any time, and one
--     that is "unknown", or whose command was killed while "sending", only an
--     hour after that state was written and within 24 hours of the row's
--     creation. Both times are the database's.
--   DELETE: never.
-- The guard runs with the caller's rights and a fixed search_path.
-- This file grants nothing. With it, database-grants (runtime_grants) gives:
--   mail dispatch: SELECT and INSERT on this table and UPDATE of its state;
--     SELECT of started_at and sender_until of stewardship_service_status;
--   worker: SELECT of this table's created_at, state and state_at.
-- No other login's right changes.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- Django's DDL for the model, in PostgreSQL's deparsed form.
CREATE TABLE "stewardship_update_notice" ("id" varchar(16) NOT NULL PRIMARY KEY, "outcome" varchar(16) NOT NULL, "created_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL, "state" varchar(16) NOT NULL, "state_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL,
    CONSTRAINT "update_notice_run" CHECK (((id)::text ~ '^[0-9a-f]{16}$'::text)),
    CONSTRAINT "update_notice_outcome" CHECK (((outcome)::text = ANY ((ARRAY['refused'::character varying, 'deferred'::character varying, 'abandoned'::character varying, 'failed'::character varying, 'interrupted'::character varying])::text[]))),
    CONSTRAINT "update_notice_state" CHECK (((state)::text = ANY ((ARRAY['sending'::character varying, 'sent'::character varying, 'undelivered'::character varying, 'unknown'::character varying])::text[]))));
CREATE INDEX "stewardship_update_notice_id_77aeb912_like" ON "stewardship_update_notice" ("id" varchar_pattern_ops);
REVOKE ALL ON public.stewardship_update_notice FROM PUBLIC;

CREATE FUNCTION public.stewardship_update_notice_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE
    owner boolean := pg_has_role(current_user,
        (SELECT nspowner FROM pg_namespace WHERE nspname='public'),'USAGE');
BEGIN
    IF TG_OP='DELETE' THEN
        RAISE EXCEPTION 'An update notice is never deleted' USING ERRCODE='42501';
    END IF;
    IF owner THEN
        RETURN NEW;
    END IF;
    IF current_user IS DISTINCT FROM 'pk_stewardship_mail_dispatch' THEN
        RAISE EXCEPTION 'Only mail dispatch records an update notice' USING ERRCODE='42501';
    END IF;
    IF TG_OP='INSERT' THEN
        IF NEW.state NOT IN ('sending','undelivered') THEN
            RAISE EXCEPTION 'An update notice starts unsent' USING ERRCODE='23514';
        END IF;
        NEW.created_at:=statement_timestamp();
    ELSE
        IF NEW.id IS DISTINCT FROM OLD.id OR NEW.outcome IS DISTINCT FROM OLD.outcome
           OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'An update notice keeps its run' USING ERRCODE='23514';
        END IF;
        IF NOT (OLD.state='sending' AND NEW.state IN ('sent','undelivered','unknown')
             OR OLD.state='undelivered' AND NEW.state='sending'
             -- What may have arrived: again after an hour, and for a day. A
             -- time still to come is from a clock that was put right.
             OR OLD.state IN ('sending','unknown') AND NEW.state='sending'
                AND statement_timestamp() NOT BETWEEN OLD.state_at-interval '1 hour'
                                                  AND OLD.state_at+interval '1 hour'
                AND statement_timestamp()<OLD.created_at+interval '24 hours') THEN
            RAISE EXCEPTION 'An update notice may not take this state now' USING ERRCODE='23514';
        END IF;
    END IF;
    NEW.state_at:=statement_timestamp();
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.stewardship_update_notice_guard_v1() FROM PUBLIC;
CREATE TRIGGER stewardship_update_notice_guard BEFORE INSERT OR UPDATE OR DELETE ON public.stewardship_update_notice
FOR EACH ROW EXECUTE FUNCTION public.stewardship_update_notice_guard_v1();

-- Refuse to commit unless the table (with no PUBLIC privilege), its checks
-- and index, the guard (the caller's rights, a fixed search_path, no PUBLIC
-- EXECUTE) and its trigger are all installed as declared. Missing objects are
-- checked first, on their own, because the casts below would otherwise fail
-- with their own error.
DO $check$
BEGIN
    IF to_regclass('public.stewardship_update_notice') IS NULL
       OR to_regprocedure('public.stewardship_update_notice_guard_v1()') IS NULL THEN
        RAISE EXCEPTION 'Migration 0261: the update notice objects are not installed';
    END IF;
    IF EXISTS(SELECT 1 FROM pg_class c, aclexplode(coalesce(c.relacl,
                  acldefault('r',c.relowner))) a
              WHERE c.oid='public.stewardship_update_notice'::regclass AND a.grantee=0) THEN
        RAISE EXCEPTION 'Migration 0261: PUBLIC holds a privilege on the table';
    END IF;
    IF (SELECT count(*) FROM pg_constraint
        WHERE conrelid='public.stewardship_update_notice'::regclass
          AND conname IN ('update_notice_run','update_notice_outcome','update_notice_state')
          AND contype='c' AND convalidated)<>3
       OR NOT EXISTS(SELECT 1 FROM pg_index i
        WHERE i.indexrelid=to_regclass('public.stewardship_update_notice_id_77aeb912_like')
          AND i.indisvalid) THEN
        RAISE EXCEPTION 'Migration 0261: a check or the index was not created';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_proc p
        WHERE p.oid='public.stewardship_update_notice_guard_v1()'::regprocedure
          AND NOT p.prosecdef
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND p.prosrc LIKE '%current_user IS DISTINCT FROM ''pk_stewardship_mail_dispatch''%'
          AND p.prosrc LIKE '%OLD.state=''undelivered'' AND NEW.state=''sending''%'
          AND p.prosrc LIKE '%NOT BETWEEN OLD.state_at-interval ''1 hour''%'
          AND p.prosrc LIKE '%<OLD.created_at+interval ''24 hours''%'
          AND p.prosrc LIKE '%NEW.state_at:=statement_timestamp()%')
       OR has_function_privilege('public','public.stewardship_update_notice_guard_v1()','EXECUTE') THEN
        RAISE EXCEPTION 'Migration 0261: the guard is not the one this file installs';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_trigger t
        WHERE t.tgrelid='public.stewardship_update_notice'::regclass
          AND t.tgname='stewardship_update_notice_guard' AND t.tgenabled='O'
          AND t.tgfoid='public.stewardship_update_notice_guard_v1()'::regprocedure
          AND t.tgtype=31) THEN
        RAISE EXCEPTION 'Migration 0261: the guard trigger was not created';
    END IF;
END
$check$;
