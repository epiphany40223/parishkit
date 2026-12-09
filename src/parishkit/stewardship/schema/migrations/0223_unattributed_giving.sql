-- Frozen forward migration file 0223 (the repository-wide file sequence):
-- giving attached to no current Family (#2922; data spec "Giving attached
-- to no current Family"). This file is installed by the Django migration
-- that names it in FROZEN_SQL and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and
-- checks that its copies of the three replaced functions equal the
-- fresh-install baseline's (schema/functions.sql). Reversing needs its own
-- forward migration.
--
-- In-period anonymous pledges and contributions (no Family and no Member),
-- and since #2921 those naming a Family or Member ParishSoft no longer
-- lists, are parish income that no current Family holds. A full load
-- counted or described them but stored no amounts, so no total could
-- include them. Each is now stored with the snapshot, all of them, as one
-- more content-addressed source collection, "unattributed", staged,
-- validated, promoted, compacted and discarded exactly as the Family
-- pledges and contributions are. This file adds:
--   stewardship_source_unattributed     new: one payload version per
--                                       record (model SourceUnattributed):
--                                       its kind, fund, amount, date and
--                                       reason (anonymous or unlisted), and
--                                       no Family key; kind, fund_key and
--                                       reason are also columns, which the
--                                       payload guard checks against the
--                                       payload, and CHECKs close kind and
--                                       reason
--   stewardship_snapshot_unattributed   new: the snapshot membership map
--                                       (model SnapshotUnattributed)
--   stewardship_source_membership_guard the shared membership guard (a
--                                       trigger on every membership
--                                       table): it now also resolves an
--                                       unattributed payload's identity
--   stewardship_source_corpus_evidence  the evidence the snapshot guard
--                                       recomputes when a snapshot becomes
--                                       ready: it now counts and digests
--                                       the new collection and requires
--                                       each record's fund in the snapshot
--   stewardship_setup_disposable_payload_v1
--                                       an expired setup's payload
--                                       deletion: it now admits the new
--                                       collection too
-- The new tables reuse the shared guards unchanged in kind: the payload
-- guard (immutable, canonical, digest-checked, deleted only by expired
-- setup disposal or a live compaction lease) and the membership guard
-- (written only by the snapshot's live staging owner, deleted only once
-- compacted, rejected or expired). A snapshot promoted before this file
-- has no such collection; its counts and digest are unchanged, since the
-- evidence is recomputed only when a snapshot becomes ready.
--
-- The snapshot statistics definer (0086) and the completion statistics
-- trigger are not replaced: they keep analyzing the nine large membership
-- tables, and the new one holds a few hundred rows per snapshot at most,
-- which autovacuum's own statistics plan well (one index scan by
-- snapshot_id).
--
-- The replaced functions keep their attributes (none is a definer, so
-- there is no ALTER to repeat). The tables, their indexes and triggers are
-- made only if missing, so the users-swap database tests can run the file
-- again once they drop its tables. The tables grant nothing to PUBLIC. The
-- file ends with a DO block that refuses to commit unless all of it is
-- installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- Django's DDL for the two models, in PostgreSQL's deparsed form, with the
-- foreign keys inline so the file runs again whole.
CREATE TABLE IF NOT EXISTS "stewardship_source_unattributed" ("id" uuid NOT NULL PRIMARY KEY, "created_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL, "actor_id" uuid NULL, "correlation_id" uuid NOT NULL, "organization_id" bigint NOT NULL CHECK ((organization_id >= 0)), "source_key" varchar(200) NOT NULL, "digest" varchar(64) NOT NULL, "canonical" text NOT NULL, "fund_key" varchar(200) NOT NULL, "kind" varchar(16) NOT NULL, "reason" varchar(16) NOT NULL,
    CONSTRAINT "sourceunattributed_identity_digest" UNIQUE ("organization_id", "source_key", "digest"),
    CONSTRAINT "sourceunattributed_valid_identity" CHECK (((organization_id > 0) AND (NOT ((source_key)::text = ''::text)) AND ((digest)::text ~ '^[0-9a-f]{64}$'::text))),
    CONSTRAINT "source_unattributed_kind" CHECK (((kind)::text = ANY ((ARRAY['pledge'::character varying, 'contribution'::character varying])::text[]))),
    CONSTRAINT "source_unattributed_reason" CHECK (((reason)::text = ANY ((ARRAY['anonymous'::character varying, 'unlisted'::character varying])::text[]))));
CREATE INDEX IF NOT EXISTS "stewardship_source_unattributed_correlation_id_116059ae" ON "stewardship_source_unattributed" ("correlation_id");
CREATE INDEX IF NOT EXISTS "stewardship_source_unattributed_fund_key_36c7ccba" ON "stewardship_source_unattributed" ("fund_key");
CREATE INDEX IF NOT EXISTS "stewardship_source_unattributed_fund_key_36c7ccba_like" ON "stewardship_source_unattributed" ("fund_key" varchar_pattern_ops);
CREATE TABLE IF NOT EXISTS "stewardship_snapshot_unattributed" ("id" uuid NOT NULL PRIMARY KEY, "created_at" timestamp with time zone DEFAULT (STATEMENT_TIMESTAMP()) NOT NULL, "actor_id" uuid NULL, "correlation_id" uuid NOT NULL, "source_key" varchar(200) NOT NULL, "snapshot_id" uuid NOT NULL, "payload_id" uuid NOT NULL,
    CONSTRAINT "snapshotunattributed_identity" UNIQUE ("snapshot_id", "source_key"),
    CONSTRAINT "stewardship_snapshot_snapshot_id_6ea3cdfb_fk_stewardsh" FOREIGN KEY ("snapshot_id") REFERENCES "stewardship_source_snapshot" ("id") DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT "stewardship_snapshot_payload_id_02d710cc_fk_stewardsh" FOREIGN KEY ("payload_id") REFERENCES "stewardship_source_unattributed" ("id") DEFERRABLE INITIALLY DEFERRED);
CREATE INDEX IF NOT EXISTS "stewardship_snapshot_unattributed_correlation_id_324efbd4" ON "stewardship_snapshot_unattributed" ("correlation_id");
CREATE INDEX IF NOT EXISTS "stewardship_snapshot_unattributed_snapshot_id_6ea3cdfb" ON "stewardship_snapshot_unattributed" ("snapshot_id");
CREATE INDEX IF NOT EXISTS "stewardship_snapshot_unattributed_payload_id_02d710cc" ON "stewardship_snapshot_unattributed" ("payload_id");
REVOKE ALL ON public.stewardship_source_unattributed FROM PUBLIC;
REVOKE ALL ON public.stewardship_snapshot_unattributed FROM PUBLIC;

-- The shared guards, as on the Family pledge and contribution tables: the
-- payload guard also checks the three relation columns against the payload.
CREATE OR REPLACE TRIGGER source_unattributed_payload BEFORE INSERT OR DELETE OR UPDATE ON public.stewardship_source_unattributed FOR EACH ROW EXECUTE FUNCTION public.stewardship_source_payload_guard('fund_key', 'kind', 'reason');
CREATE OR REPLACE TRIGGER snapshot_unattributed_membership BEFORE INSERT OR DELETE OR UPDATE ON public.stewardship_snapshot_unattributed FOR EACH ROW EXECUTE FUNCTION public.stewardship_source_membership_guard('stewardship_source_unattributed');

-- The membership guard resolves the new payload table's identity too.
CREATE OR REPLACE FUNCTION public.stewardship_source_membership_guard() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
DECLARE snapshot public.stewardship_source_snapshot%ROWTYPE;
        payload_key text;
        payload_org bigint;
        snapshot_id uuid;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'Snapshot membership is immutable' USING ERRCODE='23514';
    END IF;
    snapshot_id := CASE WHEN TG_OP='DELETE'
        THEN OLD.snapshot_id ELSE NEW.snapshot_id END;
    SELECT * INTO snapshot FROM public.stewardship_source_snapshot WHERE id=snapshot_id
        FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Snapshot membership requires its manifest'
            USING ERRCODE='23514';
    END IF;
    IF TG_OP = 'DELETE' THEN
        -- The worker may delete only an expired setup's exact membership, or,
        -- while it owns the live compaction lease, the membership of a
        -- snapshot already marked compacted (the snapshot guard admits that
        -- mark only for an unpinned, non-current manifest) or of rejected
        -- staging, which never became source truth.
        IF current_user='pk_stewardship_worker'
           AND NOT public.stewardship_setup_disposable_snapshot_v1(OLD.snapshot_id)
           AND NOT ((snapshot.compacted_at IS NOT NULL OR snapshot.state='rejected')
               AND EXISTS (
               SELECT 1 FROM public.stewardship_source_lease l
               JOIN public.stewardship_task_run t ON t.id=l.owner_id
               WHERE l.phase='compaction' AND l.expires_at > clock_timestamp()
                 AND t.state='running' AND t.fence=l.task_fence
                 AND t.worker_id=l.worker_id
                 AND t.lease_expires_at > clock_timestamp()))
        THEN
            RAISE EXCEPTION 'Worker deletion requires exact expired setup membership'
                USING ERRCODE='23514';
        END IF;
        IF snapshot.compacted_at IS NULL AND snapshot.state <> 'rejected' THEN
            RAISE EXCEPTION 'Reconstructable snapshot membership is protected'
                USING ERRCODE='23514';
        END IF;
        RETURN OLD;
    END IF;
    IF snapshot.state <> 'staging' OR NOT EXISTS (
        SELECT 1 FROM public.stewardship_source_lease l JOIN public.stewardship_task_run t
          ON t.id=l.owner_id WHERE l.owner_id=snapshot.task_id
          AND l.fence=snapshot.source_fence AND l.phase IN ('full','delta')
          AND l.expires_at > clock_timestamp() AND t.state='running'
          AND t.fence=l.task_fence AND t.worker_id=l.worker_id
          AND t.lease_expires_at > clock_timestamp()
    ) THEN
        RAISE EXCEPTION 'Snapshot membership requires live staging ownership'
            USING ERRCODE='23514';
    END IF;
    CASE TG_ARGV[0]
    WHEN 'stewardship_source_family' THEN
        SELECT source_key,organization_id INTO payload_key,payload_org
        FROM public.stewardship_source_family WHERE id=NEW.payload_id;
    WHEN 'stewardship_source_member' THEN
        SELECT source_key,organization_id INTO payload_key,payload_org
        FROM public.stewardship_source_member WHERE id=NEW.payload_id;
    WHEN 'stewardship_source_contact' THEN
        SELECT source_key,organization_id INTO payload_key,payload_org
        FROM public.stewardship_source_contact WHERE id=NEW.payload_id;
    WHEN 'stewardship_source_address' THEN
        SELECT source_key,organization_id INTO payload_key,payload_org
        FROM public.stewardship_source_address WHERE id=NEW.payload_id;
    WHEN 'stewardship_source_ministry' THEN
        SELECT source_key,organization_id INTO payload_key,payload_org
        FROM public.stewardship_source_ministry WHERE id=NEW.payload_id;
    WHEN 'stewardship_source_roster' THEN
        SELECT source_key,organization_id INTO payload_key,payload_org
        FROM public.stewardship_source_roster WHERE id=NEW.payload_id;
    WHEN 'stewardship_source_fund' THEN
        SELECT source_key,organization_id INTO payload_key,payload_org
        FROM public.stewardship_source_fund WHERE id=NEW.payload_id;
    WHEN 'stewardship_source_pledge' THEN
        SELECT source_key,organization_id INTO payload_key,payload_org
        FROM public.stewardship_source_pledge WHERE id=NEW.payload_id;
    WHEN 'stewardship_source_contribution' THEN
        SELECT source_key,organization_id INTO payload_key,payload_org
        FROM public.stewardship_source_contribution WHERE id=NEW.payload_id;
    WHEN 'stewardship_source_unattributed' THEN
        SELECT source_key,organization_id INTO payload_key,payload_org
        FROM public.stewardship_source_unattributed WHERE id=NEW.payload_id;
    ELSE
        RAISE EXCEPTION 'Unknown membership payload type' USING ERRCODE='23514';
    END CASE;
    IF payload_key IS DISTINCT FROM NEW.source_key
       OR payload_org IS DISTINCT FROM snapshot.organization_id THEN
        RAISE EXCEPTION 'Snapshot membership identity differs from its payload'
            USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;

-- The snapshot guard's evidence counts and digests the new collection and
-- resolves each record's fund inside the snapshot.
CREATE OR REPLACE FUNCTION public.stewardship_source_corpus_evidence(snapshot_id uuid) RETURNS jsonb
    LANGUAGE plpgsql
    AS $_$
DECLARE kind text;
        items jsonb;
        item_count bigint;
        manifest jsonb := '{}'::jsonb;
        counts jsonb := '{}'::jsonb;
        relation text[];
        invalid boolean;
BEGIN
    -- 'unattributed' (#2922, 0223) is the giving no current Family holds.
    FOREACH kind IN ARRAY ARRAY['family','member','contact','address','ministry',
        'roster','fund','pledge','contribution','unattributed'] LOOP
        EXECUTE format('SELECT COALESCE(jsonb_object_agg(m.source_key,p.digest),'
            '''{}''::jsonb),count(*) FROM %I m JOIN %I p ON p.id=m.payload_id '
            'WHERE m.snapshot_id=$1', 'stewardship_snapshot_'||kind,
            'stewardship_source_'||kind) INTO items,item_count USING snapshot_id;
        manifest := manifest || jsonb_build_object(kind,items);
        counts := counts || jsonb_build_object(kind,item_count);
    END LOOP;
    FOREACH relation SLICE 1 IN ARRAY ARRAY[
        ['member','family_key','family'], ['roster','member_key','member'],
        ['roster','ministry_key','ministry'], ['pledge','family_key','family'],
        ['pledge','fund_key','fund'], ['contribution','family_key','family'],
        ['contribution','fund_key','fund'], ['unattributed','fund_key','fund']
    ] LOOP
        -- An empty collection has nothing to resolve, so an unchanged quick
        -- update (no rows at all) runs no check (#629).
        CONTINUE WHEN counts->>relation[1]='0';
        -- Read this snapshot's references first (its snapshot_id index, then
        -- each payload by primary key), materialized so the planner cannot
        -- walk every retained payload and each one's rows in every snapshot
        -- sharing it instead (#629).
        EXECUTE format('WITH c AS MATERIALIZED (SELECT p.%4$I AS parent_key '
            'FROM %1$I m JOIN %2$I p ON p.id=m.payload_id WHERE m.snapshot_id=$1) '
            'SELECT EXISTS(SELECT 1 FROM c WHERE NOT EXISTS(SELECT 1 FROM %3$I parent '
            'WHERE parent.snapshot_id=$1 AND parent.source_key=c.parent_key))',
            'stewardship_snapshot_'||relation[1], 'stewardship_source_'||relation[1],
            'stewardship_snapshot_'||relation[3], relation[2])
            INTO invalid USING snapshot_id;
        IF invalid THEN
            RAISE EXCEPTION 'Source corpus has unresolved relationships'
                USING ERRCODE='23514';
        END IF;
    END LOOP;
    FOREACH kind IN ARRAY ARRAY['contact','address'] LOOP
        CONTINUE WHEN counts->>kind='0';
        EXECUTE format('WITH c AS MATERIALIZED (SELECT p.owner_kind,p.owner_key '
            'FROM %I m JOIN %I p ON p.id=m.payload_id WHERE m.snapshot_id=$1) '
            'SELECT EXISTS(SELECT 1 FROM c '
            'LEFT JOIN stewardship_snapshot_family f ON f.snapshot_id=$1 '
            'AND f.source_key=c.owner_key AND c.owner_kind=''family'' '
            'LEFT JOIN stewardship_snapshot_member b ON b.snapshot_id=$1 '
            'AND b.source_key=c.owner_key AND c.owner_kind=''member'' '
            'WHERE f.id IS NULL AND b.id IS NULL)',
            'stewardship_snapshot_'||kind,'stewardship_source_'||kind)
            INTO invalid USING snapshot_id;
        IF invalid THEN
            RAISE EXCEPTION 'Source corpus has an unresolved contact owner'
                USING ERRCODE='23514';
        END IF;
    END LOOP;
    RETURN jsonb_build_object('counts', counts, 'digest', encode(sha256(convert_to(
        stewardship_source_canonical(manifest),'UTF8')),'hex'));
END;
$_$;

-- An expired setup's disposal deletes the new collection's payloads too.
CREATE OR REPLACE FUNCTION public.stewardship_setup_disposable_payload_v1(kind text, identifier uuid) RETURNS boolean
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $_$
DECLARE permitted boolean;
BEGIN
    IF kind NOT IN ('family','member','contact','address','ministry','roster',
                    'fund','pledge','contribution','unattributed') THEN
        RETURN false;
    END IF;
    -- Each payload must still have an exact expired-setup membership. The
    -- service deletes payloads before those memberships in the same transaction;
    -- deferred foreign keys reject any attempt to leave a dangling reference.
    EXECUTE format('SELECT count(*)>0 AND bool_and('
        'public.stewardship_setup_disposable_snapshot_v1(snapshot_id)) '
        'FROM public.%I WHERE payload_id=$1', 'stewardship_snapshot_'||kind)
        INTO permitted USING identifier;
    RETURN COALESCE(permitted,false);
END $_$;

-- Refuse to commit unless both tables, their closing checks, their two
-- guards and the three replaced functions are installed as declared, and
-- PUBLIC holds nothing on the tables. It reads only the catalog. The
-- missing tables are checked first, on their own, because PostgreSQL does
-- not short-circuit OR and the ::regclass casts below would otherwise fail
-- with their own error.
DO $check$
BEGIN
    IF to_regclass('public.stewardship_source_unattributed') IS NULL
       OR to_regclass('public.stewardship_snapshot_unattributed') IS NULL THEN
        RAISE EXCEPTION 'Migration 0223: the unattributed giving tables are not installed';
    END IF;
    IF (SELECT count(*) FROM pg_constraint
        WHERE conrelid='public.stewardship_source_unattributed'::regclass
          AND ((conname IN ('source_unattributed_kind','source_unattributed_reason',
                            'sourceunattributed_valid_identity') AND contype='c')
            OR (conname='sourceunattributed_identity_digest' AND contype='u')))<>4
       OR NOT EXISTS (SELECT 1 FROM pg_constraint
        WHERE conrelid='public.stewardship_snapshot_unattributed'::regclass
          AND conname='snapshotunattributed_identity' AND contype='u')
       OR (SELECT count(*) FROM pg_constraint
        WHERE conrelid='public.stewardship_snapshot_unattributed'::regclass
          AND contype='f' AND condeferrable AND condeferred
          AND confrelid IN ('public.stewardship_source_snapshot'::regclass,
                            'public.stewardship_source_unattributed'::regclass))<>2 THEN
        RAISE EXCEPTION 'Migration 0223: an unattributed giving constraint is not installed';
    END IF;
    -- Both guards fire before every insert, update and delete, row by row
    -- (tgtype bits: 1 row, 2 before, 4 insert, 8 delete, 16 update), with
    -- the arguments the Family pledge and contribution tables pass.
    IF (SELECT count(*) FROM pg_trigger t
        WHERE NOT t.tgisinternal AND t.tgenabled='O' AND t.tgtype=31 AND (
            (t.tgrelid='public.stewardship_source_unattributed'::regclass
                AND t.tgname='source_unattributed_payload'
                AND t.tgfoid='public.stewardship_source_payload_guard()'::regprocedure
                AND t.tgargs='fund_key\000kind\000reason\000'::bytea)
            OR (t.tgrelid='public.stewardship_snapshot_unattributed'::regclass
                AND t.tgname='snapshot_unattributed_membership'
                AND t.tgfoid='public.stewardship_source_membership_guard()'::regprocedure
                AND t.tgargs='stewardship_source_unattributed\000'::bytea)))<>2 THEN
        RAISE EXCEPTION 'Migration 0223: an unattributed giving guard is not attached';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc
        WHERE oid='public.stewardship_source_membership_guard()'::regprocedure
          AND prosrc LIKE '%WHEN ''stewardship_source_unattributed'' THEN%') THEN
        RAISE EXCEPTION 'Migration 0223: stewardship_source_membership_guard was not replaced';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc
        WHERE oid='public.stewardship_source_corpus_evidence(uuid)'::regprocedure
          AND prosrc LIKE '%''contribution'',''unattributed''] LOOP%'
          AND prosrc LIKE '%[''unattributed'',''fund_key'',''fund'']%') THEN
        RAISE EXCEPTION 'Migration 0223: stewardship_source_corpus_evidence was not replaced';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc
        WHERE oid='public.stewardship_setup_disposable_payload_v1(text,uuid)'::regprocedure
          AND prosrc LIKE '%''contribution'',''unattributed'') THEN%') THEN
        RAISE EXCEPTION 'Migration 0223: stewardship_setup_disposable_payload_v1 was not replaced';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_class c, aclexplode(c.relacl) a
        WHERE c.oid IN ('public.stewardship_source_unattributed'::regclass,
                        'public.stewardship_snapshot_unattributed'::regclass)
          AND a.grantee=0) THEN
        RAISE EXCEPTION 'Migration 0223: PUBLIC holds a privilege on unattributed giving';
    END IF;
END
$check$;
