-- Frozen forward migration file 0281 (the repository-wide file sequence,
-- assigned by the coordinator): last year's starting file, uploaded for the
-- first campaign of a new site (#527).
--
-- This file is installed by its Django migration in the accounts app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- An Administrator of a new site may start Create the campaign from the file
-- that last year's site gave. The file has to wait between two pages. This
-- file adds:
--   stewardship_campaign_setup_file            new: at most one row, the
--                                              uploaded bytes with their
--                                              sha256, the file's name, who,
--                                              when and a version (model
--                                              CampaignSetupUpload)
--   stewardship_campaign_setup_file_guard_v1   new: who may write it, and when
--
-- What was found in the file is not kept: each page reads the bytes again.
-- Nothing that exists is replaced.
--   INSERT and UPDATE: only in the name of a current Administrator, and only
--     while the first campaign may be created: Testing mode, no restore
--     review, no campaign in any state. The bytes are 1 to 29360128 (28 MiB)
--     and their sha256 is theirs. The guard sets the time and the version,
--     which starts at 1 and grows by one with each replacement.
--   DELETE: not guarded. A row that nobody needs is only removed.
-- The guard runs with the caller's rights and a fixed search_path.
-- This file grants nothing. With it, database-grants (runtime_grants) gives
-- web SELECT, INSERT, UPDATE and DELETE on this table; no other login gets a
-- right, and none that a login has changes.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- Django's DDL for the model, in PostgreSQL's deparsed form.
CREATE TABLE "stewardship_campaign_setup_file" ("id" smallint NOT NULL PRIMARY KEY, "version" bigint NOT NULL, "name" varchar(200) NOT NULL, "sha256" varchar(64) NOT NULL, "data" bytea NOT NULL, "uploaded_by" uuid NOT NULL, "uploaded_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL,
    CONSTRAINT "campaign_setup_file_one" CHECK ((id = 1)),
    CONSTRAINT "campaign_setup_file_name" CHECK (((name)::text ~ '^[^[:cntrl:]/]+$'::text)),
    CONSTRAINT "campaign_setup_file_sha256" CHECK (((sha256)::text ~ '^[0-9a-f]{64}$'::text)));
REVOKE ALL ON public.stewardship_campaign_setup_file FROM PUBLIC;

CREATE FUNCTION public.stewardship_campaign_setup_file_guard_v1() RETURNS trigger
LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp AS $$
BEGIN
    -- An Administrator only, as every Campaign setup page requires.
    IF NOT public.stewardship_export_authorized_v1(NEW.uploaded_by,true) THEN
        RAISE EXCEPTION 'A starting file needs an Administrator' USING ERRCODE='42501';
    END IF;
    -- The state in which Create the campaign may add the first campaign
    -- (single_campaign.first_campaign_admitted), without its ParishSoft data.
    IF NOT EXISTS (SELECT 1 FROM public.stewardship_system_configuration s
           WHERE s.mode='testing' AND NOT s.restore_review_required
             AND s.current_campaign_id IS NULL)
       OR EXISTS (SELECT 1 FROM public.stewardship_campaign) THEN
        RAISE EXCEPTION 'A starting file is for the first campaign only' USING ERRCODE='23514';
    END IF;
    IF octet_length(NEW.data) NOT BETWEEN 1 AND 29360128
       OR NEW.sha256 IS DISTINCT FROM encode(sha256(NEW.data),'hex') THEN
        RAISE EXCEPTION 'A starting file keeps its own size and digest' USING ERRCODE='23514';
    END IF;
    NEW.version:=CASE WHEN TG_OP='INSERT' THEN 1 ELSE OLD.version+1 END;
    NEW.uploaded_at:=statement_timestamp();
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.stewardship_campaign_setup_file_guard_v1() FROM PUBLIC;
CREATE TRIGGER stewardship_campaign_setup_file_guard BEFORE INSERT OR UPDATE ON public.stewardship_campaign_setup_file
FOR EACH ROW EXECUTE FUNCTION public.stewardship_campaign_setup_file_guard_v1();

-- Refuse to commit unless the table (with no PUBLIC privilege), its checks, the guard (the caller's rights, a fixed search_path, no PUBLIC
-- EXECUTE) and its trigger are all installed as declared. Missing objects are
-- checked first, on their own, because the casts below would otherwise fail
-- with their own error.
DO $check$
BEGIN
    IF to_regclass('public.stewardship_campaign_setup_file') IS NULL
       OR to_regprocedure('public.stewardship_campaign_setup_file_guard_v1()') IS NULL THEN
        RAISE EXCEPTION 'Migration 0281: the starting file''s objects are not installed';
    END IF;
    IF EXISTS(SELECT 1 FROM pg_class c, aclexplode(coalesce(c.relacl,
                  acldefault('r',c.relowner))) a
              WHERE c.oid='public.stewardship_campaign_setup_file'::regclass AND a.grantee=0) THEN
        RAISE EXCEPTION 'Migration 0281: PUBLIC holds a privilege on the table';
    END IF;
    IF (SELECT count(*) FROM pg_constraint
        WHERE conrelid='public.stewardship_campaign_setup_file'::regclass
          AND conname IN ('campaign_setup_file_one','campaign_setup_file_name',
                          'campaign_setup_file_sha256')
          AND contype='c' AND convalidated)<>3 THEN
        RAISE EXCEPTION 'Migration 0281: a check was not created';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM pg_proc p
        WHERE p.oid='public.stewardship_campaign_setup_file_guard_v1()'::regprocedure
          AND NOT p.prosecdef
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND p.prosrc LIKE '%stewardship_export_authorized_v1(NEW.uploaded_by,true)%'
          AND p.prosrc LIKE '%s.mode=''testing'' AND NOT s.restore_review_required%'
          AND p.prosrc LIKE '%EXISTS (SELECT 1 FROM public.stewardship_campaign)%'
          AND p.prosrc LIKE '%NOT BETWEEN 1 AND 29360128%'
          AND p.prosrc LIKE '%encode(sha256(NEW.data),''hex'')%')
       OR has_function_privilege('public','public.stewardship_campaign_setup_file_guard_v1()','EXECUTE') THEN
        RAISE EXCEPTION 'Migration 0281: the guard is not the one this file installs';
    END IF;
    -- BEFORE each row's INSERT and UPDATE (tgtype ROW|BEFORE|INSERT|UPDATE = 23).
    IF NOT EXISTS(SELECT 1 FROM pg_trigger t
        WHERE t.tgrelid='public.stewardship_campaign_setup_file'::regclass
          AND t.tgname='stewardship_campaign_setup_file_guard' AND t.tgenabled='O'
          AND t.tgfoid='public.stewardship_campaign_setup_file_guard_v1()'::regprocedure
          AND t.tgtype=23) THEN
        RAISE EXCEPTION 'Migration 0281: the guard trigger was not created';
    END IF;
END
$check$;
