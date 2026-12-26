-- Frozen forward migration file 0269 (the repository-wide file sequence,
-- assigned centrally): the parish's colour palette (#3012; Stewardship UI
-- spec, "Accent and identity"). This file is installed by its Django
-- migration in the accounts app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest.
--
-- It adds one check to stewardship_configuration_version: the palette in a
-- configuration document's parish values, where there is one, is the code of
-- one of the six palettes. A document without one gives NULL, which passes and
-- means teal. A JSON null is refused, as the application's schema refuses it.
--
-- There is no column for it. The document keeps the value, and everything that
-- draws in the palette reads it there. The offline users upgrade reads and
-- writes stewardship_parish before this migration can run (it waits for the
-- users swap), so a new column there would break it.
--
-- No existing document has a palette, so every site stays teal; no row is
-- rewritten. No grant changes, and no function or trigger is created or
-- replaced, so there is no SECURITY DEFINER to re-assert. The DO block at the
-- end refuses to commit unless the check is installed as described and no
-- document has a palette yet. No temporary objects: the migration login has no
-- TEMP privilege. Reversing needs its own forward migration.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

ALTER TABLE "stewardship_configuration_version" ADD CONSTRAINT "configuration_palette" CHECK ((((canonical_document #> '{sections,parish,0,values,palette}'::text[]))::text = ANY (ARRAY['"teal"'::text, '"blue"'::text, '"burgundy"'::text, '"green"'::text, '"purple"'::text, '"brown"'::text])));

DO $check$
BEGIN
    -- The check, validated, exactly as PostgreSQL deparses it.
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint k
        JOIN pg_class c ON c.oid=k.conrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname='stewardship_configuration_version'
          AND k.conname='configuration_palette' AND k.contype='c' AND k.convalidated
          AND pg_get_constraintdef(k.oid)='CHECK ((((canonical_document #>'
              ||' ''{sections,parish,0,values,palette}''::text[]))::text = ANY (ARRAY['
              ||'''"teal"''::text, ''"blue"''::text, ''"burgundy"''::text, '
              ||'''"green"''::text, ''"purple"''::text, ''"brown"''::text])))') THEN
        RAISE EXCEPTION 'Migration 0269: configuration_palette is not installed on stewardship_configuration_version';
    END IF;
    -- Additive: no existing configuration has chosen a palette.
    IF EXISTS (SELECT 1 FROM public.stewardship_configuration_version
               WHERE canonical_document #> '{sections,parish,0,values,palette}' IS NOT NULL) THEN
        RAISE EXCEPTION 'Migration 0269: an existing configuration already has a palette';
    END IF;
END
$check$;
