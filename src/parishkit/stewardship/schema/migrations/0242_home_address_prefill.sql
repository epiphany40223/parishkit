-- Frozen forward migration file 0242 (the repository-wide file sequence,
-- assigned by the coordinator): the Family form's home address starts from
-- ParishSoft's primary address (#3257; parishioner portal spec, "Family
-- census"). This file is installed by its Django migration in the responses
-- app and must never change once released;
-- tests/stewardship/test_schema_migration_files.py pins its digest and
-- checks the replaced functions' copies here against the baseline
-- (schema/functions.sql, schema/guards.sql). Reversing needs its own
-- forward migration.
--
-- Until now the home address was always "unavailable", so every Family typed
-- it and every answer was a change with no old value. This file adds
-- stewardship_response_source_address_v1, the one SQL reading of
-- ParishSoft's primary address, and replaces four functions:
--   * stewardship_response_household_source_v1: the home address is that
--     reading, where the snapshot has an address record for the Family. The
--     mailing address and the email opt-out stay unavailable.
--   * stewardship_response_comparison_v1: an address with no country whose
--     region is a US one and whose postal code is a ZIP code compares as a
--     US one. ParishSoft gives no country and none is stored as its own, yet
--     a Family that leaves the address as the form shows it, with United
--     States, has changed nothing. Every address stored before this has a
--     country, so none compares differently.
--   * stewardship_refresh_census_source_v1: the refresh checks read the home
--     address the same way, so a state's name or an address blank in
--     ParishSoft confirms a change as its code or no address does.
--   * stewardship_submission_effects_v1: an Ignored home address the form
--     showed as ParishSoft has it stays Ignored when the Family leaves it,
--     as an Ignored Member field does.
-- Responses and proposed changes already stored are not touched: each keeps
-- the old value recorded with it, "not available" for an earlier home
-- address. No table, row, trigger, index or grant changes: the web login and
-- the source worker read the address tables already.
--
-- CREATE OR REPLACE keeps owners and grants. Each function runs as its
-- invoker, so there is no SECURITY DEFINER to state again. The file ends
-- with a DO block that refuses to commit unless all of it is installed as
-- declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced functions' owners, grants, rights and settings before the
-- replacement, compared in the DO block. A transaction-local setting holds
-- them, not a temporary table: the migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0242_acl', (
    SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
        ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text, ';' ORDER BY p.proname)
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname IN (
        'stewardship_response_household_source_v1','stewardship_response_comparison_v1',
        'stewardship_refresh_census_source_v1','stewardship_submission_effects_v1')), true);

-- ParishSoft's primary address (the snapshot's address fields) as the Family
-- form's parts, or NULL when every part is blank. No country: ParishSoft
-- gives none. responses/census.py (source_address) must give the same text.
CREATE FUNCTION public.stewardship_response_source_address_v1(fields jsonb)
    RETURNS jsonb LANGUAGE plpgsql IMMUTABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    parts jsonb; value jsonb; code text; zip text[]; four text;
    regions constant jsonb := '{"AA":"AA","AE":"AE","AK":"AK","AL":"AL","ALABAMA":"AL","ALASKA":"AK","AMERICAN SAMOA":"AS",
        "AP":"AP","AR":"AR","ARIZONA":"AZ","ARKANSAS":"AR","ARMED FORCES AMERICAS":"AA",
        "ARMED FORCES EUROPE":"AE","ARMED FORCES PACIFIC":"AP","AS":"AS","AZ":"AZ","CA":"CA",
        "CALIFORNIA":"CA","CO":"CO","COLORADO":"CO","CONNECTICUT":"CT","CT":"CT","DC":"DC",
        "DE":"DE","DELAWARE":"DE","DISTRICT OF COLUMBIA":"DC","FL":"FL","FLORIDA":"FL","GA":"GA",
        "GEORGIA":"GA","GU":"GU","GUAM":"GU","HAWAII":"HI","HI":"HI","IA":"IA","ID":"ID",
        "IDAHO":"ID","IL":"IL","ILLINOIS":"IL","IN":"IN","INDIANA":"IN","IOWA":"IA","KANSAS":"KS",
        "KENTUCKY":"KY","KS":"KS","KY":"KY","LA":"LA","LOUISIANA":"LA","MA":"MA","MAINE":"ME",
        "MARYLAND":"MD","MASSACHUSETTS":"MA","MD":"MD","ME":"ME","MI":"MI","MICHIGAN":"MI",
        "MINNESOTA":"MN","MISSISSIPPI":"MS","MISSOURI":"MO","MN":"MN","MO":"MO","MONTANA":"MT",
        "MP":"MP","MS":"MS","MT":"MT","NC":"NC","ND":"ND","NE":"NE","NEBRASKA":"NE","NEVADA":"NV",
        "NEW HAMPSHIRE":"NH","NEW JERSEY":"NJ","NEW MEXICO":"NM","NEW YORK":"NY","NH":"NH",
        "NJ":"NJ","NM":"NM","NORTH CAROLINA":"NC","NORTH DAKOTA":"ND",
        "NORTHERN MARIANA ISLANDS":"MP","NV":"NV","NY":"NY","OH":"OH","OHIO":"OH","OK":"OK",
        "OKLAHOMA":"OK","OR":"OR","OREGON":"OR","PA":"PA","PENNSYLVANIA":"PA","PR":"PR",
        "PUERTO RICO":"PR","RHODE ISLAND":"RI","RI":"RI","SC":"SC","SD":"SD","SOUTH CAROLINA":"SC",
        "SOUTH DAKOTA":"SD","TENNESSEE":"TN","TEXAS":"TX","TN":"TN","TX":"TX","UM":"UM",
        "US MINOR OUTLYING ISLANDS":"UM","US VIRGIN ISLANDS":"VI","UT":"UT","UTAH":"UT","VA":"VA",
        "VERMONT":"VT","VI":"VI","VIRGINIA":"VA","VT":"VT","WA":"WA","WASHINGTON":"WA",
        "WEST VIRGINIA":"WV","WI":"WI","WISCONSIN":"WI","WV":"WV","WY":"WY","WYOMING":"WY"}';
BEGIN
    -- Every run of white space or control characters is one space.
    SELECT jsonb_object_agg(part,btrim(regexp_replace(normalize(coalesce(raw,''),NFC),
            U&'[\0001-\0020\007F\0085\00A0\1680\2000-\200A\2028\2029\202F\205F\3000]+',' ','g'),' '))
        INTO parts
        FROM (VALUES ('line1',fields->>'primaryAddress1'),
            ('line2',concat_ws(' ',fields->>'primaryAddress2',fields->>'primaryAddress3')),
            ('city',fields->>'primaryCity'),('region',fields->>'primaryState'),
            ('postal_code',fields->>'primaryPostalCode'),('plus',fields->>'primaryZipPlus')) given(part,raw);
    -- A US state's code, for its code or name in any case, with or without
    -- periods ("C": only plain letters change case).
    code := regions->>upper(replace(parts->>'region','.','') COLLATE "C");
    IF code IS NOT NULL THEN
        parts := parts || jsonb_build_object('region',code);
        zip := regexp_match(parts->>'postal_code','^([0-9]{5})[- ]?([0-9]{4})?$');
        IF zip IS NOT NULL THEN
            four := coalesce(nullif(zip[2],'0000'),parts->>'plus');
            parts := parts || jsonb_build_object('postal_code',zip[1]||
                CASE WHEN four ~ '^[0-9]{4}$' AND four<>'0000' THEN '-'||four ELSE '' END);
        END IF;
    END IF;
    -- A part too long for the form is left blank, never cut.
    SELECT jsonb_object_agg(part,CASE WHEN length(parts->>part)<=most THEN parts->>part ELSE '' END)
        INTO value
        FROM (VALUES ('line1',200),('line2',200),('city',100),('region',100),
            ('postal_code',32)) limits(part,most);
    RETURN CASE WHEN EXISTS (SELECT 1 FROM jsonb_each_text(value) held WHERE held.value<>'')
        THEN value || '{"country":""}'::jsonb END;
END;
$$;

-- ParishSoft's value of a household field (baseline: schema/functions.sql).
CREATE OR REPLACE FUNCTION public.stewardship_response_household_source_v1(
    input_snapshot uuid, input_family uuid, input_key text, input_field text)
    RETURNS jsonb LANGUAGE sql STABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT CASE WHEN stewardship_response_household_source_v1.input_field='home_address'
            AND jsonb_typeof(address.fields)='object'
        THEN jsonb_build_object('available',true,
            'value',public.stewardship_response_source_address_v1(address.fields))
        ELSE jsonb_build_object('available',false,'value',NULL) END
    FROM public.stewardship_snapshot_family membership
    JOIN public.stewardship_family_campaign family ON membership.source_key=family.family_duid::text
    LEFT JOIN LATERAL (SELECT source.canonical::jsonb->'fields' AS fields
        FROM public.stewardship_snapshot_address held
        JOIN public.stewardship_source_address source ON source.id=held.payload_id
        WHERE held.snapshot_id=membership.snapshot_id
          AND held.source_key='family:'||family.family_duid::text||':primary') address ON true
    WHERE membership.snapshot_id=stewardship_response_household_source_v1.input_snapshot
      AND family.id=stewardship_response_household_source_v1.input_family
      AND family.family_duid::text=stewardship_response_household_source_v1.input_key
      AND stewardship_response_household_source_v1.input_field IN ('home_address','mailing_address','email_opt_out')
$$;

-- The canonical census comparison (baseline: schema/functions.sql).
CREATE OR REPLACE FUNCTION public.stewardship_response_comparison_v1(input_field text, input_value jsonb)
    RETURNS text LANGUAGE plpgsql IMMUTABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE normalized_value text; component text; normalized_address jsonb;
BEGIN
    IF input_field IS NULL OR input_field NOT IN (
        'prefix','first_name','middle_name','last_name','suffix','nickname','maiden_name',
        'birth_date','gender','email','home_phone','mobile_phone','work_phone','marital_status','language',
        'home_address','mailing_address','email_opt_out','moved_household','deceased_status','death_date','new_member') THEN
        RAISE EXCEPTION 'Unsupported response comparison field' USING ERRCODE='23514';
    END IF;
    IF input_value IS NULL OR input_value='null'::jsonb THEN RETURN NULL; END IF;
    IF input_field='new_member' THEN
        IF jsonb_typeof(input_value) <> 'object'
           OR NOT (input_value OPERATOR(pg_catalog.?&) ARRAY['prefix','first_name','middle_name','last_name','suffix','nickname',
               'maiden_name','birth_date','gender','email','home_phone','mobile_phone','work_phone','marital_status','language'])
           OR input_value-ARRAY['prefix','first_name','middle_name','last_name','suffix','nickname',
               'maiden_name','birth_date','gender','email','home_phone','mobile_phone','work_phone','marital_status','language'] <> '{}'::jsonb THEN
            RAISE EXCEPTION 'Invalid proposed Member comparison' USING ERRCODE='23514';
        END IF;
        SELECT jsonb_object_agg(key,public.stewardship_response_comparison_v1(key,value))
          INTO normalized_address FROM jsonb_each(input_value);
        RETURN normalized_address::text;
    END IF;
    IF input_field IN ('home_phone','mobile_phone','work_phone') THEN
        IF jsonb_typeof(input_value)='object' THEN
            IF jsonb_typeof(input_value->'display') IS DISTINCT FROM 'string'
               OR input_value IS DISTINCT FROM public.stewardship_response_phone_record_v1(input_value->>'display') THEN
                RAISE EXCEPTION 'Invalid phone display/comparison record' USING ERRCODE='23514';
            END IF;
            RETURN public.stewardship_response_phone_key_v1(input_value->>'display')::text;
        ELSIF input_value='""'::jsonb THEN
            RETURN public.stewardship_response_phone_key_v1('')::text;
        ELSE
            RAISE EXCEPTION 'Invalid phone response value' USING ERRCODE='23514';
        END IF;
    END IF;
    IF input_field IN ('email_opt_out','moved_household','deceased_status') THEN
        IF jsonb_typeof(input_value) <> 'boolean' THEN
            RAISE EXCEPTION 'Invalid response boolean value' USING ERRCODE='23514';
        END IF;
        RETURN input_value::text;
    END IF;
    IF input_field IN ('home_address','mailing_address') THEN
        IF jsonb_typeof(input_value) <> 'object' THEN
            RAISE EXCEPTION 'Invalid response address value' USING ERRCODE='23514';
        END IF;
        IF NOT (input_value OPERATOR(pg_catalog.?&) ARRAY['line1','line2','city','region','postal_code','country'])
           OR input_value-ARRAY['line1','line2','city','region','postal_code','country'] <> '{}'::jsonb THEN
            RAISE EXCEPTION 'Invalid response address components' USING ERRCODE='23514';
        END IF;
        normalized_address := '{}'::jsonb;
        FOREACH component IN ARRAY ARRAY['line1','line2','city','region','postal_code','country'] LOOP
            IF jsonb_typeof(input_value->component) <> 'string' THEN
                RAISE EXCEPTION 'Invalid response address component' USING ERRCODE='23514';
            END IF;
            normalized_address := normalized_address || jsonb_build_object(component,
                public.stewardship_response_comparison_v1('email',input_value->component));
        END LOOP;
        -- An address with no country whose region and postal code can only be
        -- US ones compares as a US one (#3257): ParishSoft gives no country,
        -- and the Family form shows United States there
        -- (responses/census.py, inferred_country).
        IF normalized_address->>'country'='' AND normalized_address->>'postal_code' ~ '^[0-9]{5}(-[0-9]{4})?$'
           AND normalized_address->>'region'=ANY(string_to_array(
               'aa,ae,ak,al,ap,ar,as,az,ca,co,ct,dc,de,fl,ga,gu,hi,ia,id,il,in,ks,ky,la,ma,md,me,mi,mn,mo,mp,ms,mt,nc,nd,ne,nh,nj,nm,nv,ny,oh,ok,or,pa,pr,ri,sc,sd,tn,tx,um,ut,va,vi,vt,wa,wi,wv,wy',',')) THEN
            normalized_address := normalized_address || '{"country":"us"}'::jsonb;
        END IF;
        RETURN normalized_address::text;
    END IF;
    IF jsonb_typeof(input_value) <> 'string' OR length(input_value#>>'{}')>8192 THEN
        RAISE EXCEPTION 'Invalid response comparison value' USING ERRCODE='23514';
    END IF;
    normalized_value := btrim(normalize(input_value#>>'{}',NFC),
        U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680\2000\2001\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000');
    IF input_field IN ('birth_date','death_date') THEN
        IF input_value#>>'{}' !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN
            RAISE EXCEPTION 'Invalid response civil date' USING ERRCODE='23514';
        END IF;
        BEGIN
            PERFORM (normalized_value::date);
        EXCEPTION WHEN datetime_field_overflow OR invalid_datetime_format THEN
            RAISE EXCEPTION 'Invalid response civil date' USING ERRCODE='23514';
        END;
    END IF;
    IF input_field='email' THEN
        RETURN casefold(normalized_value COLLATE pg_catalog.pg_unicode_fast);
    END IF;
    RETURN normalized_value;
END;
$$;

-- The refresh checks' reading of one census change (0138's body), with the
-- home address read as above, so one blank in ParishSoft reads as no address.
CREATE OR REPLACE FUNCTION public.stewardship_refresh_census_source_v1(
    input_snapshot uuid, input_family uuid, input_kind text, input_key text,
    input_field text)
    RETURNS jsonb LANGUAGE plpgsql STABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    family_key text;
    family_value jsonb;
    member_value jsonb;
    member_family text;
    address jsonb;
BEGIN
    SELECT f.family_duid::text INTO family_key
        FROM public.stewardship_family_campaign f WHERE f.id=input_family;
    IF family_key IS NULL THEN RETURN NULL; END IF;
    IF input_kind='family' THEN
        IF input_field NOT IN ('email_opt_out','home_address')
           OR input_key IS DISTINCT FROM family_key THEN
            RETURN NULL;
        END IF;
        SELECT source.canonical::jsonb INTO family_value
            FROM public.stewardship_snapshot_family membership
            JOIN public.stewardship_source_family source ON source.id=membership.payload_id
            WHERE membership.snapshot_id=input_snapshot AND membership.source_key=family_key;
        IF family_value IS NULL OR family_value->'active' IS DISTINCT FROM 'true'::jsonb THEN
            RETURN NULL;
        END IF;
        IF input_field='home_address' THEN
            address := public.stewardship_response_household_source_v1(
                input_snapshot,input_family,input_key,input_field);
            RETURN CASE WHEN address->'available'='true'::jsonb THEN address END;
        END IF;
        IF jsonb_typeof(family_value->'sendNoMail') IS DISTINCT FROM 'boolean' THEN
            RETURN NULL;
        END IF;
        RETURN jsonb_build_object('available',true,'value',family_value->'sendNoMail');
    END IF;
    IF input_kind<>'member' THEN RETURN NULL; END IF;
    IF input_field NOT IN ('moved_household','deceased_status') THEN
        RETURN public.stewardship_response_field_source_v1(
            input_snapshot,input_family,input_key,input_field);
    END IF;
    SELECT member.canonical::jsonb, member.family_key INTO member_value, member_family
        FROM public.stewardship_snapshot_member membership
        JOIN public.stewardship_source_member member ON member.id=membership.payload_id
        WHERE membership.snapshot_id=input_snapshot AND membership.source_key=input_key;
    IF input_field='moved_household' THEN
        -- A death is not a move. (A Member not in the data has no row, so
        -- both tests below read NULL and the Member has left.)
        IF member_value->'deceased'='true'::jsonb THEN RETURN NULL; END IF;
        RETURN jsonb_build_object('available',true,'value',NOT coalesce(
            member_family=family_key AND member_value->'active'='true'::jsonb,false));
    END IF;
    IF member_value IS NULL OR member_family IS DISTINCT FROM family_key THEN
        RETURN NULL;
    END IF;
    RETURN jsonb_build_object('available',true,'value',
        coalesce(member_value->'deceased'='true'::jsonb,false));
END;
$$;

-- A response's completeness (baseline: schema/guards.sql).
CREATE OR REPLACE FUNCTION public.stewardship_submission_effects_v1() RETURNS trigger
    LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    answer record; source_field jsonb; submitted_key text;
    prior public.stewardship_proposed_change;
    latest_text text; prior_text text; replacement_id uuid;
    prior_followup public.stewardship_additional_information;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.stewardship_submission WHERE id=NEW.id) THEN RETURN NULL; END IF;
    IF NOT EXISTS (SELECT 1 FROM public.stewardship_family_form_baseline
                  WHERE id=NEW.baseline_id AND state='submitted')
       OR NOT EXISTS (SELECT 1 FROM public.stewardship_submission_receipt WHERE submission_id=NEW.id)
       OR EXISTS (
           SELECT source_id FROM (VALUES (NEW.reviewed_source_id),(NEW.validation_source_id)) inputs(source_id)
           WHERE NOT EXISTS (SELECT 1 FROM public.stewardship_source_pin
               WHERE parent_kind='submission' AND parent_id=NEW.id AND snapshot_id=inputs.source_id AND expires_at IS NULL)
       ) THEN
        RAISE EXCEPTION 'Submission requires atomic baseline, receipt and source protection' USING ERRCODE='23514';
    END IF;
    -- What the form showed (#1705) is its baseline's, copied unchanged: the
    -- reviewed rules below and the derived and Ministry guards trust it.
    IF ROW(NEW.reviewed_view,NEW.shown_items) IS DISTINCT FROM (
        SELECT ROW(baseline.reviewed_view,baseline.shown_items)
        FROM public.stewardship_family_form_baseline baseline WHERE baseline.id=NEW.baseline_id) THEN
        RAISE EXCEPTION 'Submission must keep what its form showed' USING ERRCODE='23514';
    END IF;
    IF NEW.mode='live' AND (
        NOT EXISTS (SELECT 1 FROM public.stewardship_family_campaign family
            WHERE family.id=NEW.family_id
              AND family.first_live_submission_id=(SELECT id FROM public.stewardship_submission
                WHERE family_id=NEW.family_id AND mode='live' ORDER BY family_version LIMIT 1)
              AND family.effective_submission_id=(SELECT id FROM public.stewardship_submission
                WHERE family_id=NEW.family_id AND mode='live' ORDER BY family_version DESC LIMIT 1))
        OR NOT EXISTS (SELECT 1 FROM public.stewardship_campaign
                       WHERE id=NEW.campaign_id AND first_live_submission_at IS NOT NULL)
        OR EXISTS (SELECT scope FROM (VALUES ('historical'),('current')) populations(scope)
            WHERE NOT EXISTS (SELECT 1 FROM public.stewardship_fact_demand
                WHERE campaign_id=NEW.campaign_id AND population_scope=populations.scope
                  AND requested_submission_watermark >= NEW.campaign_sequence))
    ) THEN
        RAISE EXCEPTION 'Live response requires atomic selectors and fact demand' USING ERRCODE='23514';
    END IF;
    -- Child guards validate rows that exist. This parent guard also detects a
    -- missing derivation owner, including replacement/withdrawal with no new row.
    IF NEW.answers->'family' OPERATOR(pg_catalog.?) 'home_address' THEN
        FOR answer IN
            SELECT 'family' AS entity, family.family_duid::text AS identity,
                   field.key AS field, field.value AS value
            FROM public.stewardship_family_campaign family,
                 jsonb_each(NEW.answers->'family') field
            WHERE family.id=NEW.family_id
              AND field.key IN ('home_address','mailing_address','email_opt_out')
            UNION ALL
            SELECT 'member', member.key, field.key, field.value
            FROM jsonb_each(NEW.answers->'members') member,
                 jsonb_each(member.value) field
            WHERE field.key <> 'confirmed'
              AND NOT (field.key='death_date' AND field.value='null'::jsonb)
            UNION ALL
            SELECT 'proposed_member', member.key, 'new_member', member.value
            FROM jsonb_each(NEW.answers->'proposed_members') member
        LOOP
            source_field := CASE answer.entity
                WHEN 'family' THEN public.stewardship_response_household_source_v1(
                    NEW.validation_source_id,NEW.family_id,answer.identity,answer.field)
                WHEN 'member' THEN public.stewardship_response_field_source_v1(
                    NEW.validation_source_id,NEW.family_id,answer.identity,answer.field)
                ELSE jsonb_build_object('available',false,'value',NULL) END;
            submitted_key := public.stewardship_response_comparison_v1(answer.field,answer.value);
            IF NOT ((source_field->'available'='true'::jsonb AND submitted_key IS NOT DISTINCT FROM
                     public.stewardship_response_comparison_v1(answer.field,source_field->'value'))
                    OR (source_field->'available'='false'::jsonb AND answer.value='null'::jsonb))
               AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposed_change proposal
                   WHERE proposal.submission_id=NEW.id AND proposal.entity_kind=answer.entity
                     AND proposal.entity_key=answer.identity AND proposal.field=answer.field)
               -- The same answer again for a change already entered by hand
               -- or published, which the download may not show yet, keeps
               -- that change and makes no row (the review pipeline's
               -- resubmission rule, #1683): the newest earlier change for
               -- the key is entered or published with this very answer, and
               -- the prior census response gave it too. Without that, an
               -- answer set back to ParishSoft's value in between (which
               -- makes no row) would let the old answer again pass with no
               -- row, where responses/proposals.py makes a new one. Not for
               -- a terminal request, which is no longer presented once
               -- entered, so asking for it again is a new request.
               AND ((answer.entity='member'
                     AND answer.field IN ('moved_household','deceased_status','death_date'))
                    OR NOT EXISTS (SELECT 1 FROM (
                   SELECT proposal.execution, proposal.submitted_value
                   FROM public.stewardship_proposed_change proposal
                   JOIN public.stewardship_submission history ON history.id=proposal.submission_id
                   WHERE history.family_id=NEW.family_id AND history.campaign_id=NEW.campaign_id
                     AND history.mode=NEW.mode
                     AND history.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
                     AND history.family_version<NEW.family_version
                     AND proposal.entity_kind=answer.entity
                     AND proposal.entity_key=answer.identity AND proposal.field=answer.field
                   ORDER BY history.family_version DESC LIMIT 1) latest
                   JOIN public.stewardship_submission census_prior
                     ON census_prior.id=public.stewardship_response_census_anchor_v1(NEW.prior_submission_id)
                   CROSS JOIN LATERAL (SELECT census_prior.answers #> CASE answer.entity
                         WHEN 'family' THEN ARRAY['family',answer.field]
                         WHEN 'member' THEN ARRAY['members',answer.identity,answer.field]
                         ELSE ARRAY['proposed_members',answer.identity] END AS value) given
                   WHERE latest.execution IN ('published','resolved_external')
                     AND public.stewardship_response_comparison_v1(answer.field,latest.submitted_value)
                         IS NOT DISTINCT FROM submitted_key
                     AND given.value IS NOT NULL
                     AND public.stewardship_response_comparison_v1(answer.field,given.value)
                         IS NOT DISTINCT FROM submitted_key))
               -- A response drawn as the reviewed form (#1705) left this
               -- answer as the form showed it (the Family's answer or the
               -- reviewer's value of a change in force on an earlier
               -- response of this Family): that change stays as it is and
               -- no row is made (reviewed rule 1; responses/proposals.py
               -- derives the same).
               AND NOT (NEW.reviewed_view AND EXISTS (
                   SELECT 1 FROM jsonb_array_elements(NEW.shown_items) shown
                   JOIN public.stewardship_proposed_change item ON item.id::text=shown->>'item'
                   JOIN public.stewardship_submission history ON history.id=item.submission_id
                   WHERE shown->>'stream'='census'
                     AND ROW(shown->>'entity',shown->>'key',shown->>'field')
                         =ROW(answer.entity,answer.identity,answer.field)
                     AND ROW(item.entity_kind,item.entity_key,item.field)
                         =ROW(answer.entity,answer.identity,answer.field)
                     AND history.family_id=NEW.family_id AND history.campaign_id=NEW.campaign_id
                     AND history.mode=NEW.mode
                     AND history.family_version<NEW.family_version
                     AND item.execution NOT IN ('cancelled','superseded')
                     AND ((shown->>'shown'='family'
                           AND public.stewardship_response_comparison_v1(answer.field,item.submitted_value)
                               IS NOT DISTINCT FROM submitted_key)
                          OR (shown->>'shown'='reviewer' AND EXISTS (
                              SELECT 1 FROM public.stewardship_proposal_review edit
                              JOIN public.stewardship_proposed_change edited ON edited.id=edit.proposal_id
                              JOIN public.stewardship_submission edited_response
                                  ON edited_response.id=edited.submission_id
                              WHERE edit.id::text=shown->>'decision' AND edit.admin_value_set
                                AND ROW(edited.entity_kind,edited.entity_key,edited.field)
                                    =ROW(item.entity_kind,item.entity_key,item.field)
                                AND edited_response.family_id=NEW.family_id
                                AND public.stewardship_response_comparison_v1(answer.field,edit.admin_value)
                                    IS NOT DISTINCT FROM submitted_key)))))
               -- A change the parish added (#2008) that a response drawn as
               -- the reviewed form left as shown, the added value in its
               -- field: no Family change is made (reviewed rule 1;
               -- responses/proposals.py derives the same). The entry names
               -- this Family's addition for this very field, not withdrawn
               -- (withdrawn is final), whose value is the answer.
               AND NOT (NEW.reviewed_view AND EXISTS (
                   SELECT 1 FROM jsonb_array_elements(NEW.shown_items) shown
                   JOIN public.stewardship_census_addition addition ON addition.id::text=shown->>'item'
                   WHERE shown->>'stream'='census' AND shown->>'shown'='parish'
                     AND ROW(shown->>'entity',shown->>'key',shown->>'field')
                         =ROW(answer.entity,answer.identity,answer.field)
                     AND ROW(addition.entity_kind,addition.entity_key,addition.field)
                         =ROW(answer.entity,answer.identity,answer.field)
                     AND addition.family_id=NEW.family_id
                     AND NOT EXISTS (SELECT 1 FROM public.stewardship_census_addition_resolution step
                         WHERE step.addition_id=addition.id AND step.action='withdrawn')
                     AND public.stewardship_response_comparison_v1(answer.field,addition.value)
                         IS NOT DISTINCT FROM submitted_key))
            THEN
                RAISE EXCEPTION 'Submitted census change requires atomic derived work' USING ERRCODE='23514';
            END IF;
            -- Under that same 'parish' entry any other answer is an
            -- ordinary Family change To review (#2008, the Administrator's
            -- decision 2), so it needs its row even where it is
            -- ParishSoft's value or an Ignored change's (the rules above
            -- would admit none); responses/proposals.py makes the same.
            IF NEW.reviewed_view
               AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposed_change proposal
                   WHERE proposal.submission_id=NEW.id AND proposal.entity_kind=answer.entity
                     AND proposal.entity_key=answer.identity AND proposal.field=answer.field)
               AND EXISTS (
                   SELECT 1 FROM jsonb_array_elements(NEW.shown_items) shown
                   JOIN public.stewardship_census_addition addition ON addition.id::text=shown->>'item'
                   WHERE shown->>'stream'='census' AND shown->>'shown'='parish'
                     AND ROW(shown->>'entity',shown->>'key',shown->>'field')
                         =ROW(answer.entity,answer.identity,answer.field)
                     AND ROW(addition.entity_kind,addition.entity_key,addition.field)
                         =ROW(answer.entity,answer.identity,answer.field)
                     AND addition.family_id=NEW.family_id
                     AND NOT EXISTS (SELECT 1 FROM public.stewardship_census_addition_resolution step
                         WHERE step.addition_id=addition.id AND step.action='withdrawn')
                     AND public.stewardship_response_comparison_v1(answer.field,addition.value)
                         IS DISTINCT FROM submitted_key)
            THEN
                RAISE EXCEPTION 'An edited census change the parish added requires a Family change' USING ERRCODE='23514';
            END IF;
        END LOOP;
        FOR prior IN
            SELECT DISTINCT ON (proposal.entity_kind,proposal.entity_key,proposal.field) proposal.*
            FROM public.stewardship_proposed_change proposal
            JOIN public.stewardship_submission history ON history.id=proposal.submission_id
            JOIN public.stewardship_submission previous ON previous.id=NEW.prior_submission_id
            WHERE history.family_id=NEW.family_id AND history.campaign_id=NEW.campaign_id
              AND history.mode=NEW.mode
              AND history.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
              AND history.family_version<=previous.family_version
              AND (history.id=public.stewardship_response_census_anchor_v1(previous.id)
                   OR (proposal.entity_kind='member'
                       AND proposal.field IN ('moved_household','deceased_status','death_date'))
                   -- An open change kept on an earlier response (#1895).
                   OR proposal.id=(SELECT newest.id FROM (
                           SELECT kept.id, kept.execution, kept.submitted_value
                           FROM public.stewardship_proposed_change kept
                           JOIN public.stewardship_submission kept_response ON kept_response.id=kept.submission_id
                           JOIN public.stewardship_submission kept_prior ON kept_prior.id=previous.id
                           WHERE kept_response.family_id=kept_prior.family_id
                             AND kept_response.campaign_id=kept_prior.campaign_id
                             AND kept_response.mode=kept_prior.mode
                             AND kept_response.rehearsal_epoch_id IS NOT DISTINCT FROM kept_prior.rehearsal_epoch_id
                             AND kept_response.family_version<=kept_prior.family_version
                             AND ROW(kept.entity_kind,kept.entity_key,kept.field)=ROW(proposal.entity_kind,proposal.entity_key,proposal.field)
                           ORDER BY kept_response.family_version DESC LIMIT 1) newest
                       JOIN public.stewardship_submission kept_census
                           ON kept_census.id=public.stewardship_response_census_anchor_v1(previous.id)
                       CROSS JOIN LATERAL (SELECT kept_census.answers #> CASE proposal.entity_kind
                             WHEN 'family' THEN ARRAY['family',proposal.field]
                             ELSE ARRAY['members',proposal.entity_key,proposal.field] END AS value) given
                       WHERE proposal.entity_kind IN ('family','member')
                         AND newest.execution NOT IN ('published','resolved_upstream','resolved_external','cancelled','superseded')
                         AND given.value IS NOT NULL
                         AND public.stewardship_response_comparison_v1(proposal.field,given.value)
                             IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(proposal.field,newest.submitted_value)))
            ORDER BY proposal.entity_kind,proposal.entity_key,proposal.field,history.family_version DESC
        LOOP
            IF prior.execution IN ('published','resolved_upstream','resolved_external','cancelled','superseded') THEN
                CONTINUE;
            END IF;
            -- Strict phase order (#1895): the same answer again for an open
            -- change ParishSoft already holds keeps it as it is, its stage
            -- and decision, until its review and step (the resubmission
            -- rule 1; rule 3 withdraws only an item whose previous answer
            -- ParishSoft does not hold). responses/proposals.py derives the
            -- same; a reviewed form's own rules are above and below.
            IF NOT NEW.reviewed_view AND prior.entity_kind IN ('family','member') AND EXISTS (
                SELECT 1 FROM (SELECT NEW.answers #> CASE prior.entity_kind
                      WHEN 'family' THEN ARRAY['family',prior.field]
                      ELSE ARRAY['members',prior.entity_key,prior.field] END AS value,
                    CASE prior.entity_kind
                      WHEN 'family' THEN public.stewardship_response_household_source_v1(
                          NEW.validation_source_id,NEW.family_id,prior.entity_key,prior.field)
                      ELSE public.stewardship_response_field_source_v1(
                          NEW.validation_source_id,NEW.family_id,prior.entity_key,prior.field) END AS source) held
                WHERE held.value IS NOT NULL AND held.source->'available'='true'::jsonb
                  AND public.stewardship_response_comparison_v1(prior.field,held.value)
                      IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(prior.field,prior.submitted_value)
                  AND public.stewardship_response_comparison_v1(prior.field,held.value)
                      IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(prior.field,held.source->'value')) THEN
                CONTINUE;
            END IF;
            -- A change a reviewed form (#1705) showed, which this response
            -- left as shown, stays as it is (reviewed rule 1): its answer
            -- equals the Family's answer or the reviewer's value the form
            -- showed, or, for an Ignored change the form showed as the
            -- baseline, the response gives no answer for it (a hidden New
            -- Member, a request shown as ParishSoft has the Member) or the
            -- baseline's own value in the form's snapshot.
            IF NEW.reviewed_view AND EXISTS (
                SELECT 1 FROM jsonb_array_elements(NEW.shown_items) shown
                CROSS JOIN LATERAL (SELECT NEW.answers #> CASE prior.entity_kind
                      WHEN 'family' THEN ARRAY['family',prior.field]
                      WHEN 'member' THEN ARRAY['members',prior.entity_key,prior.field]
                      ELSE ARRAY['proposed_members',prior.entity_key] END AS value) given
                WHERE shown->>'stream'='census' AND shown->>'item'=prior.id::text
                  AND CASE shown->>'shown'
                      WHEN 'family' THEN given.value IS NOT NULL
                          AND public.stewardship_response_comparison_v1(prior.field,given.value)
                              IS NOT DISTINCT FROM
                              public.stewardship_response_comparison_v1(prior.field,prior.submitted_value)
                      WHEN 'reviewer' THEN given.value IS NOT NULL AND EXISTS (
                          SELECT 1 FROM public.stewardship_proposal_review edit
                          JOIN public.stewardship_proposed_change edited ON edited.id=edit.proposal_id
                          JOIN public.stewardship_submission edited_response
                              ON edited_response.id=edited.submission_id
                          WHERE edit.id::text=shown->>'decision' AND edit.admin_value_set
                            AND ROW(edited.entity_kind,edited.entity_key,edited.field)
                                =ROW(prior.entity_kind,prior.entity_key,prior.field)
                            AND edited_response.family_id=NEW.family_id
                            AND public.stewardship_response_comparison_v1(prior.field,edit.admin_value)
                                IS NOT DISTINCT FROM
                                public.stewardship_response_comparison_v1(prior.field,given.value))
                      WHEN 'baseline' THEN given.value IS NULL
                          -- The home address has a baseline too (#3257).
                          OR (prior.entity_kind IN ('family','member') AND EXISTS (
                              SELECT 1 FROM (SELECT CASE prior.entity_kind
                                WHEN 'family' THEN public.stewardship_response_household_source_v1(
                                  NEW.reviewed_source_id,NEW.family_id,prior.entity_key,prior.field)
                                ELSE public.stewardship_response_field_source_v1(
                                  NEW.reviewed_source_id,NEW.family_id,prior.entity_key,prior.field) END AS source) b
                              WHERE b.source->'available'='true'::jsonb
                                AND public.stewardship_response_comparison_v1(prior.field,given.value)
                                    IS NOT DISTINCT FROM
                                    public.stewardship_response_comparison_v1(prior.field,b.source->'value')))
                      ELSE false END) THEN
                CONTINUE;
            END IF;
            -- An earlier change of a field whose change the parish added
            -- (#2008) this response left as shown stays as it is, its stage
            -- and decision (an Ignored change it was added in place of stays
            -- Ignored): the answer is the added value of a shown 'parish'
            -- entry naming this Family's addition for the field, not
            -- withdrawn. responses/proposals.py derives the same.
            IF NEW.reviewed_view AND prior.entity_kind IN ('family','member') AND EXISTS (
                SELECT 1 FROM jsonb_array_elements(NEW.shown_items) shown
                JOIN public.stewardship_census_addition addition ON addition.id::text=shown->>'item'
                CROSS JOIN LATERAL (SELECT NEW.answers #> CASE prior.entity_kind
                      WHEN 'family' THEN ARRAY['family',prior.field]
                      ELSE ARRAY['members',prior.entity_key,prior.field] END AS value) given
                WHERE shown->>'stream'='census' AND shown->>'shown'='parish'
                  AND ROW(shown->>'entity',shown->>'key',shown->>'field')
                      =ROW(prior.entity_kind,prior.entity_key,prior.field)
                  AND ROW(addition.entity_kind,addition.entity_key,addition.field)
                      =ROW(prior.entity_kind,prior.entity_key,prior.field)
                  AND addition.family_id=NEW.family_id
                  AND NOT EXISTS (SELECT 1 FROM public.stewardship_census_addition_resolution step
                      WHERE step.addition_id=addition.id AND step.action='withdrawn')
                  AND given.value IS NOT NULL
                  AND public.stewardship_response_comparison_v1(prior.field,given.value)
                      IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(prior.field,addition.value)) THEN
                CONTINUE;
            END IF;
            -- Source removal is not withdrawal of independent terminal work.
            IF prior.entity_kind='member' AND prior.field IN ('moved_household','deceased_status','death_date') THEN
                IF NOT (NEW.answers->'members' OPERATOR(pg_catalog.?) prior.entity_key) THEN CONTINUE; END IF;
                IF prior.field='death_date'
                   AND coalesce(NEW.answers#>ARRAY['members',prior.entity_key,'death_date'],'null'::jsonb)='null'::jsonb
                   AND (SELECT proposal.execution FROM public.stewardship_proposed_change proposal
                       JOIN public.stewardship_submission history ON history.id=proposal.submission_id
                       JOIN public.stewardship_submission previous ON previous.id=NEW.prior_submission_id
                       WHERE history.family_id=NEW.family_id AND history.campaign_id=NEW.campaign_id
                         AND history.mode=NEW.mode
                         AND history.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
                         AND history.family_version<=previous.family_version
                         AND proposal.entity_kind='member' AND proposal.entity_key=prior.entity_key
                         AND proposal.field='deceased_status'
                       ORDER BY history.family_version DESC LIMIT 1)
                       IN ('published','resolved_upstream','resolved_external') THEN CONTINUE; END IF;
            END IF;
            RAISE EXCEPTION 'New census response must reconcile earlier census work' USING ERRCODE='23514';
        END LOOP;
    END IF;
    -- Additional information, among the answers this response belongs to:
    -- live ones, or its own Testing rehearsal's (#3151).
    BEGIN
        SELECT answers->>'additional_information' INTO latest_text
        FROM public.stewardship_submission WHERE family_id=NEW.family_id AND mode=NEW.mode
          AND rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
        ORDER BY family_version DESC LIMIT 1;
        IF (SELECT count(*) FROM public.stewardship_additional_information item
            JOIN public.stewardship_submission response ON response.id=item.submission_id
            WHERE response.family_id=NEW.family_id AND item.disposition='current_actionable'
              AND response.mode=NEW.mode
              AND response.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id)
            <> (CASE WHEN latest_text='' THEN 0 ELSE 1 END)
           OR EXISTS (SELECT 1 FROM public.stewardship_additional_information item
               JOIN public.stewardship_submission response ON response.id=item.submission_id
               WHERE response.family_id=NEW.family_id AND item.disposition='current_actionable'
                 AND response.mode=NEW.mode
                 AND response.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
                 AND item.text IS DISTINCT FROM latest_text)
           OR (NEW.answers->>'additional_information'<>''
               AND NEW.answers->>'additional_information' IS DISTINCT FROM (
                   SELECT answers->>'additional_information' FROM public.stewardship_submission
                   WHERE id=NEW.prior_submission_id)
               AND NOT EXISTS (SELECT 1 FROM public.stewardship_additional_information
                   WHERE submission_id=NEW.id)) THEN
            RAISE EXCEPTION 'Response requires atomic follow-up derivation' USING ERRCODE='23514';
        END IF;
        SELECT answers->>'additional_information' INTO prior_text
        FROM public.stewardship_submission WHERE id=NEW.prior_submission_id;
        -- A Testing response from before migration 0238 made no request:
        -- while its Family's rehearsal has none, its text reads as none, so
        -- the Family's next response makes the request
        -- (responses/followup.py derives the same).
        IF NEW.mode='test' AND NOT EXISTS (
            SELECT 1 FROM public.stewardship_additional_information item
            JOIN public.stewardship_submission history ON history.id=item.submission_id
            WHERE history.family_id=NEW.family_id AND history.mode=NEW.mode
              AND history.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
              AND history.family_version<NEW.family_version) THEN
            prior_text := '';
        END IF;
        IF NEW.answers->>'additional_information'=coalesce(prior_text,'') THEN
            IF EXISTS (SELECT 1 FROM public.stewardship_additional_information WHERE submission_id=NEW.id) THEN
                RAISE EXCEPTION 'Repeated text must preserve existing follow-up history' USING ERRCODE='23514';
            END IF;
        ELSIF coalesce(prior_text,'')<>'' THEN
            -- Check the actual historical transition, not only the latest queue
            -- selection: a replacement is supersession, never a withdrawal.
            SELECT item.* INTO prior_followup
            FROM public.stewardship_additional_information item
            JOIN public.stewardship_submission history ON history.id=item.submission_id
            JOIN public.stewardship_submission previous ON previous.id=NEW.prior_submission_id
            WHERE history.family_id=NEW.family_id AND history.mode=NEW.mode
              AND history.rehearsal_epoch_id IS NOT DISTINCT FROM NEW.rehearsal_epoch_id
              AND history.family_version<=previous.family_version
            ORDER BY history.family_version DESC LIMIT 1;
            SELECT id INTO replacement_id FROM public.stewardship_additional_information WHERE submission_id=NEW.id;
            IF prior_followup.id IS NULL OR prior_followup.text IS DISTINCT FROM prior_text
               OR prior_followup.disposition IS DISTINCT FROM
                    (CASE WHEN NEW.answers->>'additional_information'='' THEN 'withdrawn' ELSE 'superseded' END)
               OR prior_followup.replacement_id IS DISTINCT FROM replacement_id THEN
                RAISE EXCEPTION 'Follow-up replacement requires exact linked history' USING ERRCODE='23514';
            END IF;
        END IF;
    END;
    RETURN NULL;
END;
$$;

-- Refuse to commit unless the new reading gives the parts declared above,
-- each replaced function has its new rule, the completeness check is still
-- the trigger on responses, and every replaced function kept its owner,
-- grants, rights and settings.
DO $check$
DECLARE
    sample constant jsonb := '{"primaryAddress1":" 1  Main St","primaryAddress2":"Apt 2","primaryAddress3":null,
        "primaryCity":"Town","primaryState":"Ky.","primaryPostalCode":"40000","primaryZipPlus":"1234"}';
    parts constant jsonb := '{"line1":"1 Main St","line2":"Apt 2","city":"Town","region":"KY",
        "postal_code":"40000-1234","country":""}';
BEGIN
    IF public.stewardship_response_source_address_v1(sample) IS DISTINCT FROM parts
       OR public.stewardship_response_source_address_v1('{"primaryAddress1":" "}') IS NOT NULL
       OR EXISTS (SELECT 1 FROM pg_proc p
           WHERE p.oid=to_regprocedure('public.stewardship_response_source_address_v1(jsonb)')
             AND (p.prosecdef OR p.provolatile<>'i')) THEN
        RAISE EXCEPTION 'Migration 0242: the primary address is not read as declared';
    END IF;
    IF public.stewardship_response_comparison_v1('home_address',parts)
           IS DISTINCT FROM public.stewardship_response_comparison_v1('home_address',parts||'{"country":"US"}')
       OR public.stewardship_response_comparison_v1('home_address',parts||'{"region":"ON"}')
           IS NOT DISTINCT FROM public.stewardship_response_comparison_v1('home_address',
               parts||'{"region":"ON","country":"US"}') THEN
        RAISE EXCEPTION 'Migration 0242: an address with no country does not compare as declared';
    END IF;
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND (
            (p.proname='stewardship_response_household_source_v1'
                AND strpos(p.prosrc,'stewardship_response_source_address_v1(address.fields)')>0)
            OR (p.proname='stewardship_refresh_census_source_v1'
                AND strpos(p.prosrc,'address := public.stewardship_response_household_source_v1(')>0)
            OR (p.proname='stewardship_submission_effects_v1'
                AND strpos(p.prosrc,'OR (prior.entity_kind IN (''family'',''member'') AND EXISTS (')>0)))<>3 THEN
        RAISE EXCEPTION 'Migration 0242: the home address is not read everywhere as declared';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t
           WHERE t.tgrelid='public.stewardship_submission'::regclass
             AND t.tgname='stewardship_submission_effects' AND t.tgenabled='O'
             AND t.tgfoid=to_regprocedure('public.stewardship_submission_effects_v1()')) THEN
        RAISE EXCEPTION 'Migration 0242: the completeness check is not the trigger on responses';
    END IF;
    IF current_setting('stewardship.migration_0242_acl', true) IS DISTINCT FROM (
        SELECT string_agg(p.proname||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text, ';' ORDER BY p.proname)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_response_household_source_v1','stewardship_response_comparison_v1',
            'stewardship_refresh_census_source_v1','stewardship_submission_effects_v1')) THEN
        RAISE EXCEPTION 'Migration 0242: a replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
