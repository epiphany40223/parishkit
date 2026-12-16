-- Frozen forward migration file 0243 (the repository-wide file sequence,
-- assigned by the coordinator): the Family form's email opt-out starts from
-- ParishSoft's sendNoMail flag (#3273; parishioner portal spec, "Family
-- census"). This file is installed by its Django migration in the responses
-- app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and
-- checks the replaced function's copy here against the baseline
-- (schema/functions.sql). Reversing needs its own forward migration.
--
-- Until now the opt-out was always "unavailable", although each refresh
-- stores the flag and a refresh check already confirms an entered opt-out
-- against it (stewardship_refresh_census_source_v1, not changed here). This
-- file replaces stewardship_response_household_source_v1 (0242's body): the
-- opt-out is the Family record's flag where that is true or false, and stays
-- unavailable where the record has none. The guards that read it
-- (stewardship_response_derived_guard_v1, stewardship_submission_effects_v1)
-- treat every Family field alike and need no change.
--
-- Responses and proposed changes already stored are not touched: each keeps
-- the old value recorded with it, "not available" for an earlier opt-out. No
-- table, row, trigger, index or grant changes: the web login and the source
-- worker read the Family records already.
--
-- CREATE OR REPLACE keeps the owner and grants. The function runs as its
-- invoker, so there is no SECURITY DEFINER to state again. The file ends
-- with a DO block that refuses to commit unless it is installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The function's owner, grants, rights and settings before the replacement,
-- compared in the DO block. A transaction-local setting holds them, not a
-- temporary table: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0243_acl', (
    SELECT coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
        ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
    FROM pg_proc p
    WHERE p.oid=to_regprocedure('public.stewardship_response_household_source_v1(uuid,uuid,text,text)')), true);

-- ParishSoft's value of a household field (baseline: schema/functions.sql).
-- responses/inputs.py (family_field_value) must read the same.
CREATE OR REPLACE FUNCTION public.stewardship_response_household_source_v1(
    input_snapshot uuid, input_family uuid, input_key text, input_field text)
    RETURNS jsonb LANGUAGE sql STABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT CASE WHEN stewardship_response_household_source_v1.input_field='home_address'
            AND jsonb_typeof(address.fields)='object'
        THEN jsonb_build_object('available',true,
            'value',public.stewardship_response_source_address_v1(address.fields))
        WHEN stewardship_response_household_source_v1.input_field='email_opt_out'
            AND jsonb_typeof(record.no_mail)='boolean'
        THEN jsonb_build_object('available',true,'value',record.no_mail)
        ELSE jsonb_build_object('available',false,'value',NULL) END
    FROM public.stewardship_snapshot_family membership
    JOIN public.stewardship_family_campaign family ON membership.source_key=family.family_duid::text
    LEFT JOIN LATERAL (SELECT source.canonical::jsonb->'fields' AS fields
        FROM public.stewardship_snapshot_address held
        JOIN public.stewardship_source_address source ON source.id=held.payload_id
        WHERE held.snapshot_id=membership.snapshot_id
          AND held.source_key='family:'||family.family_duid::text||':primary') address ON true
    LEFT JOIN LATERAL (SELECT source.canonical::jsonb->'sendNoMail' AS no_mail
        FROM public.stewardship_source_family source
        WHERE source.id=membership.payload_id) record ON true
    WHERE membership.snapshot_id=stewardship_response_household_source_v1.input_snapshot
      AND family.id=stewardship_response_household_source_v1.input_family
      AND family.family_duid::text=stewardship_response_household_source_v1.input_key
      AND stewardship_response_household_source_v1.input_field IN ('home_address','mailing_address','email_opt_out')
$$;

-- Refuse to commit unless the opt-out is read as declared, and the function
-- kept its owner, grants, rights and settings.
DO $check$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_response_household_source_v1(uuid,uuid,text,text)')
          AND strpos(p.prosrc,'AND jsonb_typeof(record.no_mail)=''boolean''')>0
          AND strpos(p.prosrc,'source.canonical::jsonb->''sendNoMail'' AS no_mail')>0
          AND strpos(p.prosrc,'stewardship_response_source_address_v1(address.fields)')>0) THEN
        RAISE EXCEPTION 'Migration 0243: the email opt-out is not read as declared';
    END IF;
    IF current_setting('stewardship.migration_0243_acl', true) IS DISTINCT FROM (
        SELECT coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
        FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_response_household_source_v1(uuid,uuid,text,text)')) THEN
        RAISE EXCEPTION 'Migration 0243: the replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
