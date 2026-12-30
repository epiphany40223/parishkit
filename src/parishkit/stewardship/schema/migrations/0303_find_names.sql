-- Frozen forward migration file 0303 (the repository-wide file sequence,
-- assigned centrally): a Family is found by a Member's middle and maiden name, by
-- a name typed as one word, and by the words written around a name (#4379; reports
-- spec, "Finding a Family").
--
-- This file is installed by its Django migration in the reports app and must
-- never change once released; tests/stewardship/test_schema_migration_files.py
-- pins its digest. Reversing needs its own forward migration.
--
-- Each function is its last definition whole, with only this changed:
--   stewardship_family_search_v1 (0286's body)  says of each typed word whether it
--     is put aside ("the", "family", "Mrs." beside other words) and, after "The",
--     the last name in a plural ("The Smiths").
--   stewardship_directory_report_v2 (0298's body)  the search_* steps, and the
--     order 'likely', which is Find a Family's alone. Each Member's record is read
--     once for a search, not once for each of its names.
--
-- Parameters and answers keep their shape, so the previous release's web goes on
-- working with it. Neither is SECURITY DEFINER, so there is nothing to repeat:
-- CREATE OR REPLACE keeps the owner and grants, and each statement names its fixed
-- search_path, and the directory STABLE and JIT off, again. The closing DO block
-- compares all of them with what was recorded first. No table, row, trigger, index
-- or grant changes.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The functions' grants, settings, owner and other attributes before the
-- change. A transaction-local setting holds them, not a temporary table: the
-- migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0303_acl', (
    SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_family_search_v1',
            'stewardship_directory_report_v2')), true);

-- What was typed: the whole text folded; the digits of a telephone number, if it
-- holds a run of seven or more; an email address or a part of one with "@"; and
-- each word with its part ('word', 'phone' or 'email'), its neighbours and, for a
-- street word such as "Street" or "N", the other ways to write it. A word is
-- 'aside' when it only stands around a name, such as "family": it need not be
-- found. 'ones' are the last names that a plural after "The" may be of: "The
-- Smiths" are a Smith, "The Joneses" a Jones and "The Roses" a Rose.
CREATE OR REPLACE FUNCTION public.stewardship_family_search_v1(search text) RETURNS jsonb
    LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    -- Without the invisible marks that a number copied from a phone brings.
    rest text:=regexp_replace(normalize(search,NFKC),'[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]','','g');
    address text; run text; digits text;
BEGIN
    address:=substring(rest FROM '[^\s@<>(),;:"]*@[^\s@<>(),;:"]+|[^\s@<>(),;:"]+@');
    rest:=replace(rest,coalesce(address,''),' ');
    -- An extension is no part of the number, as in the numbers stored.
    rest:=regexp_replace(rest,'([0-9]{4})\s*[;,#]?\s*(?:extension|ext|x)[.=\s]*[0-9]{1,6}(?![0-9])','\1','i');
    SELECT m[1],regexp_replace(m[1],'[^0-9]','','g') INTO run,digits
        FROM regexp_matches(rest,'([0-9][0-9\s().+/\u2010-\u2015-]*[0-9])','g') WITH ORDINALITY r(m,n)
        WHERE length(regexp_replace(m[1],'[^0-9]','','g'))>=7 ORDER BY n LIMIT 1;
    rest:=replace(rest,coalesce(run,''),' ');
    RETURN jsonb_build_object('text',stewardship_search_fold_v1(search),
        -- North American numbers are compared without their country code.
        'phone',CASE WHEN digits ~ '^1[0-9]{10}$' THEN substr(digits,2) ELSE digits END,
        'email',lower(nullif(rtrim(address,'.'),'@')),
        'words',coalesce((
            SELECT jsonb_agg(jsonb_build_object('part',w.part,'word',w.word,'aside',w.aside,'ones',w.ones,'before',w.before,'after',w.after,
                'forms',(SELECT coalesce(jsonb_agg(DISTINCT form),'[]'::jsonb) FROM (VALUES
                    ('street st'),('avenue ave av'),('road rd'),('drive dr'),('lane ln'),('court ct'),
                    ('circle cir'),('place pl'),('boulevard blvd'),('terrace ter'),('trail trl'),
                    ('parkway pkwy pky'),('highway hwy'),('square sq'),('route rte rt'),('point pt'),
                    ('ridge rdg'),('heights hts'),('crossing xing'),('saint st'),('mount mt'),('fort ft'),
                    ('north n'),('south s'),('east e'),('west w'),('northeast ne'),('northwest nw'),
                    ('southeast se'),('southwest sw'),('apartment apt'),('suite ste')) g(forms)
                    CROSS JOIN LATERAL unnest(string_to_array(g.forms,' ')) form
                    -- A word still being typed counts from its third letter.
                    WHERE EXISTS(SELECT 1 FROM unnest(string_to_array(g.forms,' ')) x
                        WHERE x=w.word OR (length(w.word)>2 AND starts_with(x,w.word)))
                      AND form<>w.word)))
            FROM (SELECT k.part,k.word,k.aside,lag(k.word) OVER beside AS before,
                    lead(k.word) OVER beside AS after,
                    CASE WHEN k.plural AND length(k.word)>3 AND k.word LIKE '%s'
                        THEN ARRAY[left(k.word,-1)]||CASE WHEN k.word LIKE '%es' THEN left(k.word,-2) END
                        END AS ones
                -- Only beside other words, or the last of them stays: a Family may be
                -- named "Family" or "The".
                FROM (SELECT c.part,c.word,c.n,c.plural,c.around AND (bool_or(NOT c.around) OVER ()
                        OR lead(c.n) OVER (ORDER BY c.n) IS NOT NULL) AS aside
                    FROM (SELECT p.part,s.word,s.n,first_value(s.word) OVER typed='the' AS plural,
                            p.part='word' AND (s.word IN
                                ('and','the','family','mr','mrs','ms','duid','envelope')
                                -- "Dr" is a street as the last word or after a number.
                                OR (s.word='dr' AND lead(s.word) OVER typed IS NOT NULL
                                    AND NOT bool_or(s.word ~ '^[0-9]') OVER typed)) AS around
                        FROM (VALUES ('word',rest),('phone',run),('email',address)) p(part,typed)
                        CROSS JOIN LATERAL regexp_split_to_table(stewardship_search_fold_v1(p.typed),' ')
                            WITH ORDINALITY s(word,n)
                        WHERE s.word<>''
                        WINDOW typed AS (PARTITION BY p.part ORDER BY s.n)) c) k
                -- "Family Circle" is a street: only an "and" is no neighbour.
                WINDOW beside AS (PARTITION BY k.part,k.word='and' ORDER BY k.n)) w),'[]'::jsonb));
END $$;

CREATE OR REPLACE FUNCTION public.stewardship_directory_report_v2(
    campaign_uuid uuid, parameters jsonb, page_number integer DEFAULT NULL
) RETURNS jsonb LANGUAGE plpgsql STABLE
-- JIT compilation cost about 2.3 s per call at 2,500 Families and saved
-- nothing: the selection itself runs in well under a second.
SET jit TO off
SET search_path TO pg_catalog,public,pg_temp AS $$
DECLARE f jsonb:=parameters->'filters'; answer jsonb;
    report_mode text:=parameters->>'mode'; epoch_uuid uuid;
    counted timestamptz:=statement_timestamp(); funnel_needed boolean;
BEGIN
    IF jsonb_typeof(parameters) IS DISTINCT FROM 'object'
       OR NOT parameters OPERATOR(pg_catalog.?&) ARRAY['filters','postal','exact','family_id']
       OR parameters-ARRAY['filters','postal','exact','family_id','responses','mode','epoch']<>'{}'::jsonb
       OR jsonb_typeof(parameters->'postal') IS DISTINCT FROM 'boolean'
       OR jsonb_typeof(parameters->'exact') IS DISTINCT FROM 'boolean'
       OR jsonb_typeof(coalesce(parameters->'responses','false'::jsonb)) IS DISTINCT FROM 'boolean'
       OR jsonb_typeof(coalesce(parameters->'mode','"production"'::jsonb)) IS DISTINCT FROM 'string'
       OR coalesce(report_mode,'production') NOT IN ('production','testing')
       OR jsonb_typeof(coalesce(parameters->'epoch','null'::jsonb)) NOT IN ('null','string')
       OR (parameters->>'epoch' IS NOT NULL AND
           parameters->>'epoch' !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
       OR (coalesce(report_mode,'production')='testing')<>(parameters->>'epoch' IS NOT NULL)
       OR jsonb_typeof(parameters->'family_id') NOT IN ('null','string')
       OR (parameters->>'family_id' IS NOT NULL AND
           parameters->>'family_id' !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
       OR (parameters->'exact'='false'::jsonb AND parameters->>'family_id' IS NOT NULL)
       OR jsonb_typeof(f) IS DISTINCT FROM 'object'
       OR NOT f OPERATOR(pg_catalog.?&) ARRAY['search','reason','phone','response','sort']
       -- reach and check are optional (= any).
       OR f-ARRAY['search','reason','phone','response','sort','reach','check']<>'{}'::jsonb
       OR EXISTS(SELECT 1 FROM jsonb_each(f) WHERE jsonb_typeof(value)<>'string')
       OR length(f->>'search')>200
       OR f->>'reason' NOT IN ('any','no_head','no_address','invalid_address','provider_refused','deliverable')
       OR f->>'phone' NOT IN ('any','yes','no')
       OR f->>'response' NOT IN ('any','yes','no','submitted','more-than-once','started',
           'progressed','opened-only','never-opened','link-followed','link-not-followed',
           'not-invited','not-submitted')
       OR f->>'sort' NOT IN ('likely','name','name_desc','duid','duid_desc','invited','invited_desc','link','link_desc',
           'opened','opened_desc','progressed','progressed_desc','submitted','submitted_desc',
           'last','last_desc','submissions','submissions_desc','envelope','envelope_desc',
           'deliverable','deliverable_desc','responded','responded_desc')
       OR coalesce(f->>'reach','any') NOT IN ('any','email','mail','neither')
       OR coalesce(f->>'check','any') NOT IN ('any','anything','mailing-name','envelope')
       OR (page_number IS NOT NULL AND page_number NOT BETWEEN 1 AND 10000)
    THEN RAISE EXCEPTION 'Invalid directory report parameters' USING ERRCODE='23514'; END IF;
    report_mode:=coalesce(report_mode,'production');
    epoch_uuid:=(parameters->>'epoch')::uuid;
    -- The funnel is read only when a filter, a column or the order uses it.
    -- The envelope number, deliverable and responded orders read the
    -- selection's own columns, not the funnel.
    funnel_needed:=f->>'response'<>'any' OR f->>'sort' NOT IN ('likely','name','name_desc','duid','duid_desc',
            'envelope','envelope_desc','deliverable','deliverable_desc','responded','responded_desc')
        OR coalesce((parameters->>'responses')::boolean,false);
    -- BEGIN DIRECTORY SELECTION
WITH selected AS MATERIALIZED (
    SELECT c.id,cc.name,
        CASE WHEN c.state='archived' THEN k.source_snapshot_id
             ELSE sc.snapshot_id END AS source_id
    FROM stewardship_campaign c
    JOIN stewardship_campaign_configuration cc ON cc.id=c.active_configuration_id
    LEFT JOIN stewardship_campaign_credentials k ON k.campaign_id=c.id
    LEFT JOIN stewardship_source_current sc ON sc.singleton
    WHERE c.id=campaign_uuid
), source AS MATERIALIZED (
    SELECT x.id,x.name,s.id AS source_id,s.generation AS source_generation,
        s.promoted_at AS source_as_of,s.organization_id
    FROM selected x JOIN stewardship_source_snapshot s ON s.id=x.source_id
    WHERE s.state='promoted' AND s.compacted_at IS NULL
), options AS (
    SELECT f AS f
), name_trim AS (
    -- Every character Python's str.strip() removes (str.isspace), so names
    -- trimmed here match family_names.py exactly: search and sort use the
    -- same string the page shows, even with tabs or no-break spaces.
    SELECT E' \t\n\x0b\x0c\r\x1c\x1d\x1e\x1f\u0085                 　'::text AS ws
), funnel AS MATERIALIZED (
    -- The Response dashboard's own per-Family rows at the instant counted.
    -- A false funnel_needed is a one-time filter: the function never runs.
    SELECT r.* FROM stewardship_family_response_v1(campaign_uuid,report_mode,epoch_uuid,counted) r
    WHERE funnel_needed
), family_source AS MATERIALIZED (
    SELECT m.source_key,p.canonical::jsonb AS value
    FROM source s JOIN stewardship_snapshot_family m ON m.snapshot_id=s.source_id
    JOIN stewardship_source_family p ON p.id=m.payload_id
    WHERE p.canonical::jsonb->'portal_eligible'='true'::jsonb
), inactive_source AS MATERIALIZED (
    -- Under a Response filter that follows a dashboard tile, the campaign's
    -- Families the current data no longer lists as active and registered,
    -- so each list keeps its dashboard count. The current data's record
    -- when it still has one, else an empty object (no name, heads or
    -- envelope). The active-only choices (and v1's yes and no) skip it.
    SELECT u.family_duid::text AS source_key,coalesce(p.canonical::jsonb,'{}'::jsonb) AS value
    FROM funnel u CROSS JOIN source s CROSS JOIN options o
    LEFT JOIN stewardship_snapshot_family m
        ON m.snapshot_id=s.source_id AND m.source_key=u.family_duid::text
    LEFT JOIN stewardship_source_family p ON p.id=m.payload_id
    WHERE o.f->>'response' NOT IN ('any','yes','no','not-invited','not-submitted')
      AND NOT EXISTS(SELECT 1 FROM family_source x WHERE x.source_key=u.family_duid::text)
), listed_source AS MATERIALIZED (
    SELECT source_key,value,true AS active FROM family_source
    UNION ALL
    SELECT source_key,value,false FROM inactive_source
), members AS NOT MATERIALIZED (
    SELECT p.source_key,p.family_key,p.canonical::jsonb AS value
    FROM source s JOIN stewardship_snapshot_member m ON m.snapshot_id=s.source_id
    JOIN stewardship_source_member p ON p.id=m.payload_id
    WHERE p.canonical::jsonb->'active'='true'::jsonb
), contacts AS NOT MATERIALIZED (
    SELECT m.source_key,p.canonical::jsonb AS value
    FROM source s JOIN stewardship_snapshot_contact m ON m.snapshot_id=s.source_id
    JOIN stewardship_source_contact p ON p.id=m.payload_id
), addresses AS NOT MATERIALIZED (
    SELECT m.source_key,p.canonical::jsonb->'fields' AS fields
    FROM source s JOIN stewardship_snapshot_address m ON m.snapshot_id=s.source_id
    JOIN stewardship_source_address p ON p.id=m.payload_id
), head_emails AS MATERIALIZED (
    -- Every head's email entries in one set-based pass. Per-Family
    -- subqueries repeated the contacts lookup once for every Family.
    SELECT f.source_key,e.value AS email
    FROM family_source f
    CROSS JOIN LATERAL jsonb_array_elements_text(f.value->'active_head_duids') h(head)
    JOIN contacts c ON c.source_key='member:'||h.head
    CROSS JOIN LATERAL jsonb_array_elements(c.value->'emails') e
), email_counts AS MATERIALIZED (
    SELECT x.source_key,count(*) AS address_count,
        count(*) FILTER (WHERE x.email->'valid'='true'::jsonb) AS eligible,
        count(*) FILTER (WHERE x.email->'valid'='true'::jsonb AND NOT EXISTS (
            SELECT 1 FROM stewardship_recipient_refusal r
            WHERE r.organization_id=s.organization_id
              AND r.family_duid=x.source_key::bigint
              AND r.address=x.email->>'value' AND NOT EXISTS (
                  SELECT 1 FROM stewardship_recipient_resolution z
                  WHERE z.refusal_id=r.id)
        )) AS deliverable
    FROM head_emails x CROSS JOIN source s
    GROUP BY x.source_key
), base AS MATERIALIZED (
    -- An inactive Family has no email or postal reach: campaign mail is
    -- not sent to it. Its funnel instants are the dashboard's, with the
    -- implied ones (a submission implies the form was opened and its
    -- first step passed; progress implies the form was opened).
    SELECT f.source_key,f.source_key::bigint AS family_duid,i.id AS family_id,f.active,
        CASE WHEN f.value<>'{}'::jsonb THEN
        coalesce(nullif(btrim(f.value->>'lastName',(SELECT ws FROM name_trim)),''),
            nullif(btrim(f.value->>'mailingName',(SELECT ws FROM name_trim)),''),
            nullif(concat_ws(' ',nullif(btrim(f.value->>'firstName',(SELECT ws FROM name_trim)),''),
                nullif(btrim(f.value->>'lastName',(SELECT ws FROM name_trim)),'')),''),
            -- A blank name is a gap in the data (#1216).
            'Name not recorded in ParishSoft') END AS family_name,
        -- Whether family_name is the Family's own surname, not a stand-in
        -- for a blank lastName (family_names.family_last_name, #2320).
        nullif(btrim(f.value->>'lastName',(SELECT ws FROM name_trim)),'') IS NOT NULL
            AS surname_recorded,
        coalesce(f.value->'active_head_duids','[]'::jsonb) AS head_duids,
        concat_ws(' ',f.value->>'firstName',f.value->>'lastName') AS search_name,
        coalesce(f.value->>'envelopeNumber','') AS envelope_number,
        coalesce(jsonb_array_length(f.value->'active_head_duids'),0) AS head_count,
        coalesce(ec.address_count,0) AS address_count,
        f.active AND coalesce(ec.eligible,0)>0 AS email_eligible,
        f.active AND coalesce(ec.deliverable,0)>0 AS email_deliverable,
        EXISTS(SELECT 1 FROM stewardship_submission r WHERE r.family_id=i.id
            AND r.campaign_id=campaign_uuid AND r.mode='live') AS responded,
        -- A usable mailing address: a street line and a city, plus a state or
        -- a postal code. The postal mail-merge export includes only these.
        f.active AND EXISTS(SELECT 1 FROM addresses a
            WHERE a.source_key='family:'||f.source_key||':primary'
              AND nullif(btrim(a.fields->>'primaryAddress1'),'') IS NOT NULL
              AND nullif(btrim(a.fields->>'primaryCity'),'') IS NOT NULL
              AND (nullif(btrim(a.fields->>'primaryState'),'') IS NOT NULL
                   OR nullif(btrim(a.fields->>'primaryPostalCode'),'') IS NOT NULL))
            AS mailable,
        -- The two launch-day ParishSoft data problems, as the response
        -- lists judged them (source.snapshot_names): a mailing name that is
        -- missing or only whitespace, and an envelope number of exactly 0.
        f.active AND (jsonb_typeof(f.value->'mailingName') IS DISTINCT FROM 'string'
            OR btrim(f.value->>'mailingName',(SELECT ws FROM name_trim))='') AS mailing_name_blank,
        f.active AND jsonb_typeof(f.value->'envelopeNumber')='number'
            AND f.value->>'envelopeNumber'='0' AS envelope_zero,
        u.invited_at,u.link_at,
        least(u.form_at,u.progress_at,u.submitted_at) AS form_opened_at,
        least(u.progress_at,u.submitted_at) AS progressed_at,
        u.submitted_at,u.last_submitted_at,coalesce(u.submissions,0) AS submissions
    FROM listed_source f CROSS JOIN source s
    LEFT JOIN stewardship_family_campaign i
        ON i.campaign_id=s.id AND i.family_duid=f.source_key::bigint
    LEFT JOIN email_counts ec ON ec.source_key=f.source_key
    LEFT JOIN funnel u ON u.family_id=i.id
), head_names AS MATERIALIZED (
    -- Each head's first and last name for the Family as shown
    -- (family_names.family_heads_name), encoded as
    -- stewardship_family_head_part_v1 encodes them: a JSON array
    -- [first,last], '' for a nameless head. Each head is looked up by the
    -- snapshot's unique key, which its guard keeps equal to the payload's;
    -- OFFSET 0 keeps the lookup whole. Joined to members instead, planned
    -- for one Family, every head read every Member again (#4243).
    SELECT b.source_key,array_agg(p.part ORDER BY stewardship_household_order_v1(m.value,h.head::bigint))
        FILTER (WHERE p.part<>'') AS parts
    FROM base b
    CROSS JOIN LATERAL jsonb_array_elements_text(b.head_duids) h(head)
    CROSS JOIN LATERAL (SELECT y.canonical::jsonb AS value FROM source s
        JOIN stewardship_snapshot_member x ON x.snapshot_id=s.source_id AND x.source_key=h.head
        JOIN stewardship_source_member y ON y.id=x.payload_id
        WHERE y.canonical::jsonb->'active'='true'::jsonb OFFSET 0) m
    CROSS JOIN LATERAL (SELECT btrim(coalesce(m.value->>'firstName',''),(SELECT ws FROM name_trim)),
        btrim(coalesce(m.value->>'lastName',''),(SELECT ws FROM name_trim))) t(first,last)
    CROSS JOIN LATERAL (SELECT CASE WHEN t.first='' AND t.last='' THEN ''
        ELSE jsonb_build_array(t.first,t.last)::text END) p(part)
    GROUP BY b.source_key
), rows AS MATERIALIZED (
    SELECT b.*,CASE WHEN NOT active THEN 'inactive'
        WHEN email_deliverable THEN 'deliverable'
        WHEN head_count=0 THEN 'no_head' WHEN address_count=0 THEN 'no_address'
        WHEN NOT email_eligible THEN 'invalid_address'
        ELSE 'provider_refused' END AS reason,
        -- The Family as shown (family_names.family_heads_name): "Squyres,
        -- Tracy and Jeff", or "Kelly / Thieneman, Maureen / Linda" when the
        -- heads have other surnames, or when a blank lastName leaves the
        -- Family no surname of its own (#2320). Search matches it and
        -- same-surname Families sort by it; the page computes it again for
        -- display, from the rows' surname_recorded.
        stewardship_family_heads_name_v2(family_name,surname_recorded,n.parts) AS display_name
    FROM base b LEFT JOIN head_names n ON n.source_key=b.source_key
), searched AS MATERIALIZED (
    -- The search as read (#4045); no row, and so no work below, when it is blank.
    -- 'required' counts the words that must be found: all but those put aside;
    -- 'numbers' has "duid" and "envelope" as far as typed beside others; 'plural'
    -- is whether last names are asked for by themselves.
    SELECT t.value,t.value->>'text' AS typed,t.value->>'phone' AS phone,t.value->>'email' AS email,
        n.required,n.required=1 AS single,n.numbers,n.plural,o.f->>'sort'='likely' AS likely
    FROM options o CROSS JOIN LATERAL (SELECT stewardship_family_search_v1(o.f->>'search')) t(value)
    CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE w->'aside'='false'::jsonb),
            array_agg(DISTINCT w->>'word') FILTER (WHERE w->'aside'='true'::jsonb
                AND w->>'word' IN ('duid','envelope')),
            bool_or(jsonb_typeof(w->'ones')='array')
        FROM jsonb_array_elements(t.value->'words') w) n(required,numbers,plural)
    WHERE btrim(o.f->>'search',(SELECT ws FROM name_trim))<>''
), search_words AS MATERIALIZED (
    SELECT w.* FROM searched s CROSS JOIN LATERAL jsonb_to_recordset(s.value->'words')
        AS w(part text,word text,aside boolean,ones text[],before text,after text,forms text[])
), search_members AS MATERIALIZED (
    -- Every active Member's names, in one pass over the snapshot's Members, each
    -- record read once (OFFSET 0). The matched Member is never returned.
    SELECT m.family_key,m.value->>'firstName' AS first,m.value->>'lastName' AS last,
        m.value->>'nickName' AS nick,m.value->>'middleName' AS middle,
        m.value->>'maidenName' AS maiden,m.value->>'suffix' AS suffix
    FROM (SELECT family_key,value FROM members OFFSET 0) m WHERE EXISTS(SELECT 1 FROM searched)
), search_people AS MATERIALIZED (
    -- By first, last and nickname (#664), and apart from them by the names that
    -- fewer people go by (#4379), so that a match there comes after.
    SELECT m.family_key,string_agg(concat_ws(' ',m.first,m.last,m.nick,m.last),' ') AS names,
        string_agg(concat_ws(' ',m.middle,m.maiden,m.suffix),' ') AS more,
        string_agg(m.last,' ') AS lasts
    FROM search_members m GROUP BY m.family_key
), search_joined AS MATERIALIZED (
    -- A name of several words, written as one from each word on: "de la Cruz" is
    -- delacruz and lacruz (#4379). A first and middle name too: "Maryann". Read only for a typed word long enough for it.
    SELECT j.family_key,string_agg(j.name,' ') FILTER (WHERE j.known) AS names,
        string_agg(j.name,' ') FILTER (WHERE NOT j.known) AS more
    FROM (SELECT n.family_key,n.known,array_to_string(t.words[i:],'') AS name
        FROM (SELECT m.family_key,v.known,v.name FROM search_members m CROSS JOIN LATERAL (VALUES
                (true,m.first),(true,m.last),(true,m.nick),(false,m.middle),(false,m.maiden),
                (false,m.first||' '||nullif(m.middle,''))) v(known,name)
            UNION ALL SELECT r.source_key,true,r.family_name FROM rows r WHERE r.surname_recorded) n
        CROSS JOIN LATERAL (SELECT string_to_array(stewardship_search_fold_v1(n.name),' ') OFFSET 0) t(words)
        CROSS JOIN LATERAL generate_series(1,cardinality(t.words)-1) i
        WHERE n.name ~ '[^[:alnum:]]') j
    WHERE EXISTS(SELECT 1 FROM search_words w WHERE w.part='word' AND NOT w.aside AND length(w.word)>=5)
    GROUP BY j.family_key
), search_text AS MATERIALIZED (
    -- Each Family's names and address as texts with a space around each word: its
    -- name as shown, all its first, last and nicknames, those with the address
    -- ('words'), the other names ('more'), its last names, and the joined ones.
    -- The names are folded in one call for each Family, as the call is what costs (OFFSET 0
    -- keeps it one), with a private character that no name holds between them.
    -- They are looked up in one object for each step, not joined: a join is
    -- planned for a few Families, and may go through all of them for each.
    SELECT r.source_key,r.family_duid::text AS duid,r.envelope_number AS envelope,
        ' '||coalesce(a.place,'')||' ' AS place,t.names[1] AS shown,
        rtrim(t.names[1])||t.names[2] AS names,
        rtrim(t.names[1])||t.names[2]||coalesce(a.place,'') AS words,t.names[3] AS more,t.names[4] AS lasts,
        ' '||coalesce(j.own->>0,'')||' ' AS joined_names,' '||coalesce(j.own->>1,'')||' ' AS joined_more
    FROM rows r CROSS JOIN LATERAL (SELECT (SELECT jsonb_object_agg(family_key,jsonb_build_array(names,more,lasts))
        FROM search_people)->r.source_key OFFSET 0) p(own)
    CROSS JOIN LATERAL (SELECT (SELECT jsonb_object_agg(family_key,jsonb_build_array(names,more))
        FROM search_joined)->r.source_key OFFSET 0) j(own)
    LEFT JOIN LATERAL (SELECT stewardship_search_fold_v1(string_agg(v.value,' ')) AS place
        FROM addresses a CROSS JOIN LATERAL jsonb_each_text(a.fields) v
        WHERE a.source_key='family:'||r.source_key||':primary') a ON true
    CROSS JOIN LATERAL (SELECT string_to_array(' '||stewardship_search_fold_v1(concat(r.display_name,
        U&' \E000 ',r.search_name,' ',p.own->>0,U&' \E000 ',p.own->>1,
        U&' \E000 ',CASE WHEN (SELECT plural FROM searched) THEN
            concat(p.own->>2,' ',CASE WHEN r.surname_recorded THEN r.family_name END) END))||' ',U&'\E000') OFFSET 0) t(names)
    WHERE EXISTS(SELECT 1 FROM searched)
), search_phones AS MATERIALIZED (
    -- The numbers Contact details shows: the Family's and its active Members',
    -- without extension or country code. A number stored without its area code
    -- matches the end of the one typed.
    SELECT DISTINCT c.family_key FROM (
        SELECT substr(c.source_key,8) AS family_key,c.value FROM contacts c
        WHERE starts_with(c.source_key,'family:')
        UNION ALL
        SELECT m.family_key,c.value FROM members m JOIN contacts c ON c.source_key='member:'||m.source_key
    ) c CROSS JOIN LATERAL jsonb_each_text(c.value->'phones') p
    CROSS JOIN LATERAL (SELECT regexp_replace(regexp_replace(regexp_replace(p.value,
        '([0-9])\s*[;,#xe].*$','\1','i'),'[^0-9]','','g'),'^1([0-9]{10})$','\1')) n(digits)
    JOIN searched s ON right(n.digits,length(s.phone))=s.phone
        OR (length(n.digits)=7 AND right(s.phone,7)=n.digits)
    WHERE (SELECT phone FROM searched) IS NOT NULL
), search_emails AS MATERIALIZED (
    -- The addresses Contact details shows: the active heads'.
    SELECT DISTINCT x.source_key FROM head_emails x
    JOIN searched s ON position(s.email IN lower(x.email->>'value'))>0
), search_matches AS MATERIALIZED (
    -- Every typed word that is not put aside is somewhere in the names or the
    -- address, anywhere in a word (a single letter: at its start), or is
    --   in a middle name, maiden name or suffix in the same way; but a single
    --   letter only beside two other words, as in "Mary J Smith": many middle
    --   names are one letter, and "J Smith" means a first name;
    --   of five letters or more, the start of a name written as one word;
    --   after "The", the plural of a last name: "The Williams" are no William;
    --   part of the DUID or envelope number, or beside other words all of it;
    --   a telephone number's or an email address's;
    --   another way to write a street word, beside a word of the address, so
    --   that "Mary Lane" does not list each Mary on some "Ln".
    -- What was typed as one run is enough by itself: the earlier rule, kept so
    -- that no search finds less than it did.
    -- 'likeness' is the order 'likely': counts of the typed words, the first that
    -- differs deciding. A word put aside counts only as a whole name, and the
    -- singular of a plural never as a whole one, so that Williams is before a
    -- Family William. After "DUID" or "Envelope" only that number is exact.
    SELECT t.source_key,CASE WHEN s.likely THEN (SELECT jsonb_build_array(
            coalesce(s.single AND bool_or(NOT w.aside AND (
                (w.word=t.duid AND s.numbers IS DISTINCT FROM ARRAY['envelope'])
                OR (w.word=t.envelope AND s.numbers IS DISTINCT FROM ARRAY['duid']))),false),
            count(*) FILTER (WHERE g.whole OR g.begins OR g.one),
            count(*) FILTER (WHERE g.whole),
            count(*) FILTER (WHERE position(' '||w.word||' ' IN t.more||t.joined_more)>0),
            count(*) FILTER (WHERE g.whole OR g.inside OR g.one),
            count(*) FILTER (WHERE position(g.word IN t.shown)>0
                OR EXISTS(SELECT 1 FROM unnest(w.ones) x WHERE position(' '||x||' ' IN t.shown)>0)
                OR (length(w.word)>=5 AND position(w.word IN replace(t.shown,' ',''))>0)),
            count(*) FILTER (WHERE position(g.word IN t.more||t.joined_more)>0))
        FROM search_words w CROSS JOIN LATERAL (SELECT
            ' '||w.word||CASE WHEN w.aside THEN ' ' ELSE '' END AS word,
            position(' '||w.word||' ' IN t.names||t.joined_names)>0 AS whole,
            EXISTS(SELECT 1 FROM unnest(w.ones) x WHERE position(' '||x||' ' IN t.lasts)>0) AS one,
            NOT w.aside AND position(' '||w.word IN t.names||t.joined_names)>0 AS begins,
            NOT w.aside AND length(w.word)>1 AND position(w.word IN t.names)>0 AS inside) g) END AS likeness
    FROM search_text t CROSS JOIN searched s
    WHERE s.typed<>'' AND (position(s.typed IN t.words)>0 OR NOT EXISTS(
        SELECT 1 FROM search_words w
        CROSS JOIN LATERAL (SELECT CASE WHEN length(w.word)=1 THEN ' ' ELSE '' END||w.word AS word) g
        WHERE NOT w.aside AND NOT (
            position(g.word IN t.words)>0
            OR ((length(w.word)>1 OR s.required>2) AND position(g.word IN t.more)>0)
            OR (w.part='word' AND length(w.word)>=5
                AND position(' '||w.word IN t.joined_names||t.joined_more)>0)
            OR EXISTS(SELECT 1 FROM unnest(w.ones) x WHERE position(' '||x||' ' IN t.lasts)>0)
            OR CASE WHEN s.single THEN position(w.word IN t.duid)>0 OR position(w.word IN t.envelope)>0
                ELSE w.word IN (t.duid,t.envelope) END
            OR (w.part='phone' AND t.source_key IN (SELECT family_key FROM search_phones))
            OR (w.part='email' AND t.source_key IN (SELECT source_key FROM search_emails))
            OR ((coalesce(position(w.before IN t.place),0)>0 OR coalesce(position(w.after IN t.place),0)>0)
                AND EXISTS(SELECT 1 FROM unnest(w.forms) form WHERE position(' '||form||' ' IN t.place)>0)))))
), filtered AS MATERIALIZED (
    -- 'postal' selects the mail-merge columns only; it does not narrow the
    -- rows, so mailing details cover exactly the filtered Families (#202).
    SELECT r.* FROM rows r CROSS JOIN options o
    WHERE (NOT (parameters->>'exact')::boolean OR family_id=(parameters->>'family_id')::uuid)
      AND (o.f->>'reason'='any' OR reason=o.f->>'reason')
      AND (o.f->>'phone'='any' OR (
          EXISTS(SELECT 1 FROM contacts c WHERE c.source_key='family:'||r.source_key
              AND c.value->'phones'<>'{}'::jsonb)
          OR EXISTS(SELECT 1 FROM members m JOIN contacts c
              ON c.source_key='member:'||m.source_key WHERE m.family_key=r.source_key
              AND c.value->'phones'<>'{}'::jsonb)
          )=(o.f->>'phone'='yes'))
      -- The Response choices, as the response lists chose their rows.
      AND CASE o.f->>'response'
          WHEN 'submitted' THEN submitted_at IS NOT NULL
          WHEN 'more-than-once' THEN submissions>1
          WHEN 'started' THEN form_opened_at IS NOT NULL AND submitted_at IS NULL
          WHEN 'progressed' THEN progressed_at IS NOT NULL AND submitted_at IS NULL
          WHEN 'opened-only' THEN form_opened_at IS NOT NULL AND progressed_at IS NULL
          WHEN 'never-opened' THEN invited_at IS NOT NULL AND form_opened_at IS NULL
          WHEN 'link-followed' THEN invited_at IS NOT NULL AND form_opened_at IS NULL
              AND link_at IS NOT NULL
          WHEN 'link-not-followed' THEN invited_at IS NOT NULL AND form_opened_at IS NULL
              AND link_at IS NULL
          -- A submission implies the form was opened (form_opened_at).
          -- A response status, not a postal list (#951): only Families with a
          -- campaign record, since no invitation can go to one without.
          WHEN 'not-invited' THEN active AND family_id IS NOT NULL
              AND invited_at IS NULL AND form_opened_at IS NULL
          WHEN 'not-submitted' THEN active AND submitted_at IS NULL
          -- v1's choices, as the selection before v2 read them.
          WHEN 'yes' THEN active AND submitted_at IS NOT NULL
          WHEN 'no' THEN active AND submitted_at IS NULL
          ELSE true END
      AND CASE coalesce(o.f->>'check','any')
          WHEN 'anything' THEN mailing_name_blank OR envelope_zero
          WHEN 'mailing-name' THEN mailing_name_blank
          WHEN 'envelope' THEN envelope_zero
          ELSE true END
      AND CASE coalesce(o.f->>'reach','any')
          WHEN 'email' THEN email_deliverable
          WHEN 'mail' THEN NOT email_deliverable AND mailable
          WHEN 'neither' THEN NOT email_deliverable AND NOT mailable
          ELSE true END
      AND (NOT EXISTS(SELECT 1 FROM searched)
          OR r.source_key IN (SELECT source_key FROM search_matches))
), ordered AS (
    -- Surname first, then the whole shown name, then the DUID. The DUID and
    -- each response column sort either way, a response column with missing
    -- values last, then by name. The envelope number sorts as a number with
    -- a blank one last either way; Campaign email deliverable by its state
    -- (No, by the Email availability filter's reasons in order, then No
    -- longer in this campaign, then Yes); Responded No before Yes. Each
    -- descending order is its ascending one reversed, and rows equal in it
    -- keep the default name order (#2996).
    -- 'likely' is Find a Family's (#4045, #4379), by the counts of search_matches:
    -- first the Family whose DUID or envelope number was typed; then by the words
    -- that start a word of a first, last or nickname, and that are a whole one;
    -- that are a whole word of the other names; that are anywhere in a first, last
    -- or nickname; that are in the name as shown; and that start one of the others.
    -- So "Ann Hill" is not below every Joanne on some Hill Road, nor below somebody
    -- whose maiden name was Hill, and Mary Ann Smith is before Joanne Smith. Read as one object, not joined, as in
    -- search_text.
    SELECT r.*,row_number() OVER (ORDER BY
        CASE WHEN o.f->>'sort'='likely' THEN
            (SELECT jsonb_object_agg(source_key,likeness) FROM search_matches)->r.source_key END DESC,
        CASE WHEN o.f->>'sort'='name' THEN lower(family_name) END,
        CASE WHEN o.f->>'sort'='name' THEN lower(display_name) END,
        CASE WHEN o.f->>'sort'='name_desc' THEN lower(family_name) END DESC NULLS LAST,
        CASE WHEN o.f->>'sort'='name_desc' THEN lower(display_name) END DESC NULLS LAST,
        CASE WHEN o.f->>'sort'='duid_desc' THEN family_duid END DESC,
        CASE o.f->>'sort' WHEN 'invited' THEN invited_at WHEN 'link' THEN link_at
            WHEN 'opened' THEN form_opened_at WHEN 'progressed' THEN progressed_at
            WHEN 'submitted' THEN submitted_at WHEN 'last' THEN last_submitted_at END,
        CASE o.f->>'sort' WHEN 'invited_desc' THEN invited_at WHEN 'link_desc' THEN link_at
            WHEN 'opened_desc' THEN form_opened_at WHEN 'progressed_desc' THEN progressed_at
            WHEN 'submitted_desc' THEN submitted_at WHEN 'last_desc' THEN last_submitted_at
            END DESC NULLS LAST,
        CASE WHEN o.f->>'sort'='submissions' THEN submissions END,
        CASE WHEN o.f->>'sort'='submissions_desc' THEN submissions END DESC NULLS LAST,
        CASE WHEN o.f->>'sort'='envelope' AND envelope_number ~ '^-?[0-9]+$'
            THEN envelope_number::numeric END NULLS LAST,
        CASE WHEN o.f->>'sort'='envelope_desc' AND envelope_number ~ '^-?[0-9]+$'
            THEN envelope_number::numeric END DESC NULLS LAST,
        CASE WHEN o.f->>'sort'='deliverable' THEN array_position(ARRAY['no_head','no_address',
            'invalid_address','provider_refused','inactive','deliverable'],reason) END,
        CASE WHEN o.f->>'sort'='deliverable_desc' THEN array_position(ARRAY['no_head','no_address',
            'invalid_address','provider_refused','inactive','deliverable'],reason) END DESC,
        CASE WHEN o.f->>'sort'='responded' THEN responded END,
        CASE WHEN o.f->>'sort'='responded_desc' THEN responded END DESC,
        CASE WHEN o.f->>'sort' NOT IN ('name','name_desc','duid','duid_desc') THEN lower(family_name) END,
        CASE WHEN o.f->>'sort' NOT IN ('name','name_desc','duid','duid_desc') THEN lower(display_name) END,
        family_duid) AS ordinal
    FROM filtered r CROSS JOIN options o
), page AS MATERIALIZED (
    SELECT * FROM ordered ORDER BY ordinal LIMIT CASE WHEN page_number IS NULL THEN NULL ELSE 50 END OFFSET CASE WHEN page_number IS NULL THEN 0 ELSE (page_number-1)*50 END
), page_heads AS MATERIALIZED (
    -- The shown page's heads, each looked up as in head_names.
    SELECT p.source_key,jsonb_agg(jsonb_build_object('duid',h.head,
            'name',concat_ws(' ',nullif(n.first,''),nullif(n.last,'')),
            'first',n.first,'last',n.last)
            ORDER BY stewardship_household_order_v1(m.value,h.head::bigint)) AS heads
    FROM page p
    CROSS JOIN LATERAL jsonb_array_elements_text(p.head_duids) h(head)
    CROSS JOIN LATERAL (SELECT y.canonical::jsonb AS value FROM source s
        JOIN stewardship_snapshot_member x ON x.snapshot_id=s.source_id AND x.source_key=h.head
        JOIN stewardship_source_member y ON y.id=x.payload_id
        WHERE y.canonical::jsonb->'active'='true'::jsonb OFFSET 0) m
    CROSS JOIN LATERAL (SELECT btrim(coalesce(m.value->>'firstName',''),(SELECT ws FROM name_trim)),
        btrim(coalesce(m.value->>'lastName',''),(SELECT ws FROM name_trim))) n(first,last)
    GROUP BY p.source_key
), details AS (
    -- Only the selected page constructs display-only private contact JSON.
    SELECT p.*,f.value->>'envelopeNumber' AS envelope,
        coalesce(ph.heads,'[]'::jsonb) AS heads,
        coalesce((SELECT jsonb_agg(jsonb_build_object('owner',v.owner,'kind',phone.key,
            'value',phone.value) ORDER BY v.owner,phone.key,phone.value)
            FROM (
                SELECT 'Family' AS owner,c.value FROM contacts c
                WHERE c.source_key='family:'||p.source_key
                UNION ALL
                SELECT btrim(concat_ws(' ',m.value->>'firstName',m.value->>'lastName')),
                    c.value FROM members m
                    JOIN contacts c ON c.source_key='member:'||m.source_key
                WHERE m.family_key=p.source_key
            ) v CROSS JOIN LATERAL jsonb_each_text(v.value->'phones') phone),
            '[]'::jsonb) AS phones,
        coalesce((SELECT a.fields FROM addresses a
            WHERE a.source_key='family:'||p.source_key||':primary'),
            '{}'::jsonb) AS address
    FROM page p JOIN listed_source f ON f.source_key=p.source_key
    LEFT JOIN page_heads ph ON ph.source_key=p.source_key
)
SELECT jsonb_build_object('metadata',to_jsonb(s)||jsonb_build_object('report_mode',report_mode,
        'counted_at',CASE WHEN funnel_needed THEN counted END),
    'total',(SELECT count(*) FROM filtered),
    'active_total',(SELECT count(*) FROM rows WHERE active),
    'postal_total',(SELECT count(*) FROM rows WHERE active AND NOT email_deliverable),
    'unreachable_total',(SELECT count(*) FROM rows
        WHERE active AND NOT email_deliverable AND NOT mailable),
    'rows',coalesce((SELECT jsonb_agg(
        to_jsonb(p)-ARRAY['ordinal','head_count','address_count','search_name','envelope_number','source_key','display_name','head_duids']
        ORDER BY ordinal) FROM details p),'[]'::jsonb)) INTO answer FROM source s;
    -- END DIRECTORY SELECTION
    RETURN answer;
END $$;

DO $check$
BEGIN
    -- One definition of each, whose body is exactly the one above (the md5).
    IF (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        JOIN (VALUES
            ('stewardship_family_search_v1','169d89830793516f61352b2ef0da54ee','i',
                '{"search_path=pg_catalog, public, pg_temp"}'),
            ('stewardship_directory_report_v2','9f1ff8b4376065be3fce24ef28c56f2f','s',
                '{jit=off,"search_path=pg_catalog, public, pg_temp"}')
        ) AS wanted(name, body, volatility, settings) ON wanted.name=p.proname
        WHERE n.nspname='public' AND NOT p.prosecdef
          AND p.provolatile::text=wanted.volatility
          AND p.proconfig::text=wanted.settings
          AND md5(p.prosrc)=wanted.body)<>2 THEN
        RAISE EXCEPTION 'Migration 0303: a function is not installed as written';
    END IF;
    -- The selection keeps names apart by a character that the fold must leave, and
    -- the server's own Unicode tables decide the folding, so it is tried here.
    IF stewardship_search_fold_v1(U&'A. \E000 \00C9') IS DISTINCT FROM U&'a \E000 e'
       OR (SELECT string_agg(w->>'word',' ') FILTER (WHERE w->'aside'='false'::jsonb)
               ||'/'||string_agg(w->'ones'->>0,' ')
           FROM jsonb_array_elements(stewardship_family_search_v1('The Dr. Smiths')->'words') w)
           IS DISTINCT FROM 'smiths/smith' THEN
        RAISE EXCEPTION 'Migration 0303: the search does not read text as declared';
    END IF;
    IF current_setting('stewardship.migration_0303_acl', true) IS DISTINCT FROM (
    SELECT string_agg(p.oid::regprocedure::text||'='||coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
            ||'/'||p.proisstrict::text||'/'||p.proleakproof::text||'/'||p.proparallel::text,
            ';' ORDER BY p.oid::regprocedure::text)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname IN (
            'stewardship_family_search_v1',
            'stewardship_directory_report_v2')) THEN
        RAISE EXCEPTION 'Migration 0303: a replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
