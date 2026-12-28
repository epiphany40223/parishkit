-- Frozen forward migration file 0291 (the repository-wide file sequence): the
-- configuration installer may fail a settings change that a release before #4091
-- left half applied and that can't be applied any more (#4098).
--
-- This file is installed by its Django migration in the accounts app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- stewardship_request_checkpoint_v2, whole from 0161, gains one way from
-- yaml_activated to failed. Until now such a change was tried again and again, and
-- held up every later one. The previous release works beside this: its installer
-- records that failure at the same place, after the same look at the file.
--
-- The function stays the caller's (not SECURITY DEFINER), since its rules name the
-- login that writes, and CREATE OR REPLACE keeps its owner and grants; the closing
-- DO block compares them.
--
-- No table, row, constraint, trigger or grant changes, and no table is locked.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced function's grants, settings, owner and rights, compared in the
-- DO block. A transaction-local setting holds them: the migration login has no
-- TEMP privilege.
SELECT set_config('stewardship.migration_0291_acl', (
    SELECT coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text
    FROM pg_proc p
    WHERE p.oid='public.stewardship_request_checkpoint_v2()'::regprocedure), true);

CREATE OR REPLACE FUNCTION public.stewardship_request_checkpoint_v2() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public', 'pg_temp'
    AS $$
    DECLARE
        intent stewardship_config_request%ROWTYPE;
        previous stewardship_config_checkpoint%ROWTYPE;
    BEGIN
        SELECT * INTO intent FROM stewardship_config_request
        WHERE id = NEW.request_id FOR UPDATE;
        IF NOT FOUND OR NEW.actor_id IS DISTINCT FROM intent.actor_id
           OR NEW.created_at < intent.created_at THEN
            RAISE EXCEPTION 'Invalid configuration checkpoint attribution'
                USING ERRCODE = '23514';
        END IF;
        SELECT * INTO previous FROM stewardship_config_checkpoint
        WHERE request_id = NEW.request_id ORDER BY sequence DESC LIMIT 1;
        IF NOT FOUND THEN
            IF NEW.sequence <> 1 OR NEW.state <> 'staged' THEN
                RAISE EXCEPTION 'Configuration intake must start staged'
                    USING ERRCODE = '23514';
            END IF;
        ELSE
            IF NEW.sequence <> previous.sequence + 1
               OR NEW.created_at < previous.created_at
               OR NOT (
                   (previous.state = 'staged'
                    AND NEW.state IN ('cancelled', 'validating'))
                   OR (previous.state = 'validating'
                       AND NEW.state IN ('prepared', 'failed'))
                   OR (previous.state = 'prepared'
                       AND NEW.state IN ('yaml_activated', 'failed'))
                   OR (previous.state = 'yaml_activated'
                       AND (NEW.state = 'applied'
                        -- The activation transaction refused the confirming
                        -- Administrator, who is no longer one; the installer
                        -- restores the base selection and records the refusal.
                        -- Never from the web role: its own checkpoint grant
                        -- must not be able to strand a selected candidate.
                        OR (NEW.state='failed' AND NEW.failure_code='actor_unauthorized'
                            AND current_user<>'pk_stewardship_web')
                         -- A Chairperson confirmation whose seed the promoted
                         -- source no longer shows is refused inside the
                         -- activation the same way and restored the same way.
                        OR (NEW.state='failed' AND NEW.failure_code='invalid_candidate'
                            AND intent.request_schema='chair-seed-patch-v9'
                            AND current_user<>'pk_stewardship_web')
                         -- SQL's users-form guard refused the offline users
                         -- upgrade (#952), or SQL refused the report
                         -- conversion (#1786), inside its activation: refused and
                         -- restored the same way, so the manifest never stays
                         -- ahead of the database and recovery still runs.
                        OR (NEW.state='failed' AND NEW.failure_code='invalid_candidate'
                            AND intent.request_schema IN ('operator-upgrade-users-v10',
                                'operator-upgrade-reports-v12')
                            AND current_user<>'pk_stewardship_web')
                         -- A Ministry added to a live campaign that a source
                         -- promotion dropped, or that turned inactive, after
                         -- preflight (#342) is refused and restored the same
                         -- way. Only a request whose one operation changes
                         -- nothing but a structurally locked campaign's
                         -- ministry_duids qualifies.
                        OR (NEW.state='failed' AND NEW.failure_code='invalid_candidate'
                            AND jsonb_typeof(intent.patch)='array'
                            AND jsonb_array_length(intent.patch)=1
                            AND intent.patch->0->>'section'='campaigns'
                            AND intent.patch->0->>'operation'='update'
                            AND intent.patch->0->'values' OPERATOR(pg_catalog.?) 'ministry_duids'
                            AND (intent.patch->0->'values') - 'ministry_duids'::text = '{}'::jsonb
                            AND EXISTS (SELECT 1 FROM stewardship_campaign c
                                WHERE c.id::text=intent.patch->0->>'id' AND c.structural_locked)
                            AND current_user<>'pk_stewardship_web')
                         -- A change that a release before #4091 left here, and that
                         -- can't be applied any more: its base has changed, or it no
                         -- longer passes the checks (#4098). Only the installer, which
                         -- has seen the file agree with the database first. Not an
                         -- operator's change or initial setup's, which have their own
                         -- ways out, nor one being activated.
                        OR (NEW.state='failed'
                            AND NEW.failure_code IN ('stale_base','invalid_candidate')
                            AND current_user='pk_stewardship_config_installer'
                            AND intent.authority='admin'
                            AND NOT EXISTS (SELECT 1 FROM stewardship_config_activation a
                                WHERE a.request_id=NEW.request_id)
                            AND NOT EXISTS (SELECT 1 FROM stewardship_setup_config_intent i
                                WHERE i.request_id=NEW.request_id))
                        OR (NEW.state='failed' AND NEW.failure_code='invalid_candidate'
                        AND (EXISTS(SELECT 1 FROM stewardship_campaign_config_abort b
                            JOIN stewardship_campaign_config_intent i ON i.id=b.intent_id WHERE i.request_id=NEW.request_id) OR EXISTS (
    SELECT 1 FROM public.stewardship_setup_config_abort b
    JOIN public.stewardship_setup_config_intent i ON i.id=b.intent_id
    WHERE i.request_id=NEW.request_id)))))
               ) THEN
                RAISE EXCEPTION 'Invalid configuration installer transition'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
        IF NEW.state IN ('prepared', 'yaml_activated', 'applied')
           AND NOT EXISTS (
               SELECT 1 FROM stewardship_configuration_version
               WHERE id = intent.candidate_version_id
                 AND digest = intent.candidate_digest
                 AND predecessor_id = intent.base_id
           ) THEN
            RAISE EXCEPTION 'Checkpoint requires matching prepared candidate'
                USING ERRCODE = '23514';
        END IF;
        IF NEW.state = 'applied' AND NOT EXISTS (
            SELECT 1 FROM stewardship_config_activation activation
            JOIN stewardship_system_configuration runtime
              ON runtime.active_configuration_id = activation.configuration_id
            WHERE activation.request_id = NEW.request_id
        ) THEN
            RAISE EXCEPTION 'Applied checkpoint requires matching activation'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END;
    $$;

-- Refuse to commit unless exactly this function is installed, with the owner,
-- grants and settings it had, and the trigger still calls it. It reads only the
-- catalog.
DO $check$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
                   WHERE p.oid='public.stewardship_request_checkpoint_v2()'::regprocedure
                     AND NOT p.prosecdef
                     AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
                     AND md5(p.prosrc)='e91459642c8d759b2f2d82b48e4044b1') THEN
        RAISE EXCEPTION 'Migration 0291: the checkpoint guard is not installed as written';
    END IF;
    IF current_setting('stewardship.migration_0291_acl') IS DISTINCT FROM (
    SELECT coalesce(p.proacl::text,'default')
            ||'/'||coalesce(p.proconfig::text,'')||'/'||p.proowner::regrole::text
            ||'/'||p.provolatile::text||'/'||p.prosecdef::text||'/'||p.proisstrict::text
            ||'/'||p.proleakproof::text||'/'||p.proparallel::text
    FROM pg_proc p
    WHERE p.oid='public.stewardship_request_checkpoint_v2()'::regprocedure) THEN
        RAISE EXCEPTION 'Migration 0291 changed the checkpoint guard''s grants, owner or settings';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t
                   WHERE t.tgrelid='public.stewardship_config_checkpoint'::regclass
                     AND t.tgname='stewardship_request_checkpoint_v2'
                     AND NOT t.tgisinternal AND t.tgenabled='O'
                     AND t.tgfoid='public.stewardship_request_checkpoint_v2()'::regprocedure) THEN
        RAISE EXCEPTION 'Migration 0291: the checkpoint guard is not attached';
    END IF;
END
$check$;
