-- Frozen forward migration file 0304 (the repository-wide file sequence,
-- assigned centrally): an index on the roster's Member, by which the By Ministry
-- report finds the role of a Member who asks to leave (#4424).
--
-- This file is installed by its Django migration in the source app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- For each leave request stewardship_ministry_report_v5 (last replaced by 0273)
-- looks the Member's current role up with
--     p.canonical::jsonb->>'member_key'=r.entity_key
-- on stewardship_source_roster. No index held that expression, so each lookup
-- read and parsed the whole roster, and the files of Ministry requests took
-- longer with every leave request. The index holds exactly that expression; a
-- report that writes it another way would not use it.
--
-- It is safe for every row: the payload guard (source_roster_payload) admits only
-- canonical text that is a JSON object with this key, equal to the member_key
-- column. A row without the key would be held under NULL and refuse nothing.
--
-- Plain CREATE INDEX, not CONCURRENTLY: this file runs in the migration's
-- transaction, where CONCURRENTLY is not allowed. Its SHARE lock blocks only
-- writes to this table, during the update, when nothing writes. Measured on a
-- laptop: 0.03 s and 0.2 MB for 20,000 rows, 0.3 s and 1.8 MB for 255,000. The
-- planner uses the index at once, so nothing needs an ANALYZE here. IF NOT EXISTS
-- lets the file run again (the users swap test reruns migrations), and the closing
-- check refuses another index of the same name.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

CREATE INDEX IF NOT EXISTS source_roster_payload_member ON public.stewardship_source_roster USING btree (((canonical)::jsonb ->> 'member_key'::text));

-- Refuse to commit unless the index is valid, ready and exactly as declared.
DO $check$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid
        WHERE i.relnamespace='public'::regnamespace
          AND x.indisvalid AND x.indisready
          AND pg_get_indexdef(i.oid)='CREATE INDEX source_roster_payload_member ON public.stewardship_source_roster USING btree ((((canonical)::jsonb ->> ''member_key''::text)))') THEN
        RAISE EXCEPTION 'Migration 0304: source_roster_payload_member is not installed as declared';
    END IF;
END
$check$;
