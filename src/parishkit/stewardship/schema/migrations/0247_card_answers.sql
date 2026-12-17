-- Frozen forward migration file 0247 (the repository-wide file sequence,
-- assigned centrally): each Member card's answer, All correct or Change
-- details, kept with the Family's response (#3319; parishioner portal spec,
-- "Existing Member census"). This file is installed by its Django migration
-- in the responses app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest.
--
-- It adds one column to the immutable Submission:
--   card_answers  jsonb, NULL by default: {"members": {DUID: "ok"|"edit"},
--                 "ministries": {DUID: "ok"|"edit"}}, or NULL for a response
--                 from a form that did not send it;
-- and a check that it is NULL or a JSON object. The submit validates the
-- entries; only the Family's next form reads them.
--
-- Additive only. Every existing Submission keeps every value it has and
-- reads NULL; no row is rewritten. The Submission guard already refuses
-- every UPDATE, so the column is fixed once the response is stored.
--
-- No grant changes. The web login already has table-level SELECT and INSERT
-- on the table, which cover the new column. Every other login's column
-- grants on it name only the columns it reads, so none of them can read
-- this one.
--
-- No function or trigger is created or replaced, so there is no SECURITY
-- DEFINER to re-assert. No Family code, link or session is created, revoked
-- or changed. The DO block at the end refuses to commit unless the column
-- and check are installed as described and every existing row reads NULL. No
-- temporary objects: the migration login has no TEMP privilege. Reversing
-- needs its own forward migration.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

ALTER TABLE "stewardship_submission" ADD COLUMN "card_answers" jsonb NULL;
ALTER TABLE "stewardship_submission" ADD CONSTRAINT "submission_card_answers_shape" CHECK (("card_answers" IS NULL OR jsonb_typeof("card_answers") = 'object'));

DO $check$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_attribute a
        JOIN pg_class c ON c.oid=a.attrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname='stewardship_submission'
          AND a.attname='card_answers' AND NOT a.attisdropped
          AND a.atttypid='jsonb'::regtype AND NOT a.attnotnull
          AND NOT a.atthasdef) THEN
        RAISE EXCEPTION 'Migration 0247: stewardship_submission.card_answers is not installed as a nullable jsonb without a default';
    END IF;
    -- The check, validated, exactly as PostgreSQL deparses it.
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint k
        JOIN pg_class c ON c.oid=k.conrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname='stewardship_submission'
          AND k.conname='submission_card_answers_shape' AND k.contype='c'
          AND k.convalidated
          AND pg_get_constraintdef(k.oid)='CHECK (((card_answers IS NULL)'
              ||' OR (jsonb_typeof(card_answers) = ''object''::text)))') THEN
        RAISE EXCEPTION 'Migration 0247: submission_card_answers_shape is not installed on stewardship_submission';
    END IF;
    -- Additive: every existing response reads as without card answers.
    IF EXISTS (SELECT 1 FROM public.stewardship_submission
               WHERE card_answers IS NOT NULL) THEN
        RAISE EXCEPTION 'Migration 0247: existing responses must have no card answers';
    END IF;
END
$check$;
