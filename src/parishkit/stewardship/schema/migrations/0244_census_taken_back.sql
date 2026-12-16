-- Frozen forward migration file 0244 (the repository-wide file sequence,
-- assigned by the coordinator): a Family that takes back a census answer
-- after Staff entered it in ParishSoft makes a change To review (#3281;
-- review-pipeline spec, "Taken back after it was entered"). This file is
-- installed by its Django migration in the responses app and must never
-- change once released; tests/stewardship/test_schema_migration_files.py pins
-- its digest and checks the replaced function's copy here against the
-- baseline (schema/guards.sql). Reversing needs its own forward migration.
--
-- Until now an answer equal to ParishSoft's stored value never made a change.
-- When Staff have entered a value there since it was read, the stored value is
-- old: the Family's answer went unrecorded, and the next refresh confirmed the
-- value it had taken back.
--
-- stewardship_census_entry_taken_back_v1 (new) is the one reading of "an
-- entered value no refresh has read yet, which this answer takes back". The
-- application calls it to make the change, the derived guard to admit it, and
-- Census changes to name the value.
-- stewardship_response_derived_guard_v1 (0238's body) is copied whole with two
-- changes and only these: such a change is By hand, and its answer may equal
-- ParishSoft's value. The database admits the change but does not require it.
--
-- No table, row, trigger, index or grant changes: both functions run as their
-- invoker. Only a Family's submit and the Admin pages read the new one, both on
-- the web login, which may read every table here; the worker may not, and never
-- calls it. A response stored before this file is not touched.
--
-- CREATE OR REPLACE keeps the owner and grants, and neither function is
-- SECURITY DEFINER. The file ends with a DO block that refuses to commit
-- unless both are installed as declared.
SET LOCAL check_function_bodies = false;
SET LOCAL search_path = public;

-- The replaced function's owner, grants, rights and settings, compared in the
-- DO block. A transaction-local setting holds them, not a temporary table: the
-- migration login has no TEMP privilege.
SELECT set_config('stewardship.migration_0244_acl', (
    SELECT coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
        ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
    FROM pg_proc p
    WHERE p.oid=to_regprocedure('public.stewardship_response_derived_guard_v1()')), true);

-- The entered value that a response's answer takes back, or no row: the newest
-- change of the field, before the response, that Staff marked Entered by hand
-- (even if they undid the mark, since they may have typed it) or that an update
-- run wrote, found in ParishSoft already or was writing at the submit, or a
-- change the parish added and entered after it. Not once a refresh has read
-- that value, not when the answer is that value, and not when the Family never
-- chose to give it up (below). The caller checks that the answer is ParishSoft's
-- stored value. A removed value is stored as an empty text and read back as
-- null, so the two are one value here.
--
-- Read again later it gives the same: a change an answer replaced takes no
-- more marks or checks, and an addition's steps count only up to the change
-- the response made. A move, a death, a death date and a New Member have no
-- answer that takes them back, so they are never read here.
CREATE FUNCTION public.stewardship_census_entry_taken_back_v1(
    input_submission uuid, input_entity text, input_key text, input_field text)
    RETURNS TABLE(change_id uuid, addition_id uuid, entered_value jsonb)
    LANGUAGE sql STABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
    WITH response AS (
        SELECT s.id, s.family_id, s.campaign_id, s.mode, s.rehearsal_epoch_id, s.family_version,
            place.path, public.stewardship_response_comparison_v1(input_field,nullif(s.answers #> place.path,'""'::jsonb)) AS answer,
            coalesce((SELECT min(own.created_at) FROM public.stewardship_proposed_change own
                WHERE own.submission_id=s.id AND own.entity_kind=input_entity
                  AND own.entity_key=input_key AND own.field=input_field),'infinity') AS made
        FROM public.stewardship_submission s
        CROSS JOIN LATERAL (SELECT CASE input_entity WHEN 'family' THEN ARRAY['family',input_field]
            ELSE ARRAY['members',input_key,input_field] END AS path) place
        WHERE s.id=input_submission AND input_entity IN ('family','member')
          AND input_field NOT IN ('moved_household','deceased_status','death_date')
    ), earlier AS (
        -- The Family's earlier census responses; answer is SQL NULL where one
        -- gave no answer for the field.
        SELECT s.id, s.family_version, s.answers #> r.path AS answer
        FROM response r
        JOIN public.stewardship_submission s ON s.family_id=r.family_id
            AND s.campaign_id=r.campaign_id AND s.mode=r.mode
            AND s.rehearsal_epoch_id IS NOT DISTINCT FROM r.rehearsal_epoch_id
            AND s.family_version<r.family_version
        WHERE s.answers #> ARRAY['family','home_address'] IS NOT NULL
    ), history AS (
        SELECT p.*, earlier.family_version
        FROM earlier JOIN public.stewardship_proposed_change p ON p.submission_id=earlier.id
            AND p.entity_kind=input_entity AND p.entity_key=input_key AND p.field=input_field
    ), entered AS (
        SELECT h.id, h.created_at, h.execution, h.version, h.family_version, step.version AS stepped,
            -- The value carried at that step: the latest Edit before it, for a
            -- step since undone and edited again.
            CASE WHEN given.admin_value_set IS NOT NULL THEN
                    CASE WHEN given.admin_value_set THEN given.admin_value ELSE h.submitted_value END
                WHEN h.admin_value_set THEN h.admin_value ELSE h.submitted_value END AS value
        FROM history h
        LEFT JOIN LATERAL (SELECT max(found.version) AS version FROM (
            SELECT mark.expected_version AS version
            FROM public.stewardship_proposal_resolution mark
            WHERE mark.proposal_id=h.id AND mark.action='entered'
            UNION ALL
            -- An update run's: its preflight found the value in ParishSoft, or
            -- it wrote the value, even for a change an answer replaced or Back
            -- to review reopened since, or the change is queued, or was until
            -- an answer closed it: its write may land all the same. Queueing
            -- and closing each add one to the planned version, but so does
            -- each other step, which left its own trace: a review, a mark or
            -- an undo its row at that version, and a refresh a newer snapshot.
            SELECT planned.proposal_version
            FROM public.stewardship_publication_field planned
            JOIN public.stewardship_publication_entity entity ON entity.id=planned.entity_id
            JOIN public.stewardship_publication_plan plan ON plan.id=entity.plan_id AND NOT plan.testing
            WHERE planned.proposal_id=h.id AND (planned.outcome='already_in_parishsoft'
                OR planned.outcome='write' AND (
                    EXISTS (SELECT 1 FROM public.stewardship_publication_outcome written
                        WHERE written.entity_id=entity.id AND written.result='published')
                    OR planned.proposal_version=h.version-CASE WHEN h.execution='queued' THEN 1
                            WHEN h.execution IN ('superseded','cancelled')
                                AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposal_review other
                                    WHERE other.proposal_id=h.id AND other.expected_version=planned.proposal_version)
                                AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposal_resolution other
                                    WHERE other.proposal_id=h.id AND other.expected_version=planned.proposal_version)
                                AND NOT EXISTS (SELECT 1 FROM public.stewardship_source_snapshot newer
                                    JOIN public.stewardship_source_snapshot known ON known.id=plan.source_snapshot_id
                                    WHERE newer.id=h.current_source_id AND newer.generation>known.generation)
                            THEN 2 END
                        AND EXISTS (SELECT 1 FROM public.stewardship_publication_confirmation confirmed
                            WHERE confirmed.plan_id=plan.id)))
            ) found) step ON true
        LEFT JOIN LATERAL (SELECT review.admin_value_set, review.admin_value
            FROM public.stewardship_proposal_review review
            WHERE review.proposal_id=h.id AND review.expected_version<step.version
            ORDER BY review.expected_version DESC LIMIT 1) given ON true
        WHERE h.execution IN ('published','resolved_upstream') OR step.version IS NOT NULL
        ORDER BY h.family_version DESC LIMIT 1
    ), added AS (
        SELECT addition.id, addition.value
        FROM response r
        JOIN public.stewardship_census_addition addition ON addition.family_id=r.family_id
            AND addition.entity_kind=input_entity AND addition.entity_key=input_key
            AND addition.field=input_field AND addition.created_at<r.made
            AND public.stewardship_addition_rehearsal_v1(addition.family_id,addition.created_at)
                IS NOT DISTINCT FROM r.rehearsal_epoch_id
        JOIN LATERAL (SELECT step.action FROM public.stewardship_census_addition_resolution step
            WHERE step.addition_id=addition.id AND step.created_at<r.made
            ORDER BY step.sequence DESC LIMIT 1) latest ON latest.action='entered'
        WHERE NOT EXISTS (SELECT 1 FROM entered WHERE entered.created_at>addition.created_at)
          -- ParishSoft's value is still the one it had when the parish added
          -- the change: no refresh has read another since.
          AND addition.baseline->'available'='true'::jsonb
          AND public.stewardship_response_comparison_v1(input_field,nullif(addition.baseline->'value','""'::jsonb))
              IS NOT DISTINCT FROM r.answer
        ORDER BY addition.created_at DESC LIMIT 1
    )
    SELECT NULL::uuid, added.id, added.value
    FROM response r, added
    WHERE public.stewardship_response_comparison_v1(input_field,nullif(added.value,'""'::jsonb)) IS DISTINCT FROM r.answer
    UNION ALL
    SELECT entered.id, NULL::uuid, entered.value
    FROM response r, entered
    CROSS JOIN LATERAL (SELECT public.stewardship_response_comparison_v1(
        input_field,nullif(entered.value,'""'::jsonb)) AS value) typed
    -- The Family's latest change of the field since the entered one, if any.
    LEFT JOIN LATERAL (SELECT later.family_version, public.stewardship_response_comparison_v1(
            input_field,nullif(later.submitted_value,'""'::jsonb)) AS value
        FROM history later WHERE later.family_version>entered.family_version
        ORDER BY later.family_version DESC LIMIT 1) chosen ON true
    WHERE NOT EXISTS (SELECT 1 FROM added)
      AND typed.value IS DISTINCT FROM r.answer
      AND entered.execution<>'resolved_upstream'
      -- A refresh read the value: its check of this change says so or observed
      -- it, or it stored the value on a later change. One that found another
      -- value in place of a written one (conflict) settles that too.
      AND NOT EXISTS (SELECT 1 FROM public.stewardship_refresh_check k
          WHERE k.proposal_id=entered.id AND k.item_version>coalesce(entered.stepped,entered.version-1)
            AND (k.outcome IN ('confirmed','conflict') OR k.observed->'available'='true'::jsonb
                AND public.stewardship_response_comparison_v1(input_field,nullif(k.observed->'value','""'::jsonb))
                    IS NOT DISTINCT FROM typed.value))
      AND NOT EXISTS (SELECT 1 FROM history later
          WHERE later.family_version>entered.family_version AND later.current_available
            AND public.stewardship_response_comparison_v1(input_field,nullif(later.current_value,'""'::jsonb))
                IS NOT DISTINCT FROM typed.value)
      -- The Family chose to give up the value. A response that says a Member
      -- moved or died gives no answer for the Member's other fields, and the
      -- next form then shows ParishSoft's values, which the Family did not
      -- choose. So after one, only the Family's latest change counts: it gave
      -- up the value if it was to another one, whatever the form shows now.
      AND (input_entity='family' OR chosen.family_version IS NOT NULL AND chosen.value IS DISTINCT FROM typed.value
          OR NOT EXISTS (SELECT 1 FROM earlier gone WHERE gone.answer IS NULL
              AND gone.family_version>coalesce(chosen.family_version,entered.family_version)))
$$;

-- The guard of every response's derived rows (baseline: schema/guards.sql),
-- 0238's body with the two changes above.
CREATE OR REPLACE FUNCTION public.stewardship_response_derived_guard_v1() RETURNS trigger
    LANGUAGE plpgsql SET search_path TO pg_catalog, public, pg_temp
AS $$
DECLARE
    response public.stewardship_submission;
    predecessor public.stewardship_proposed_change;
    source_field jsonb;
    expected_baseline jsonb;
    carries_intent boolean;
    submitted_key text;
    baseline_key text;
    current_key text;
    expected_execution text;
    expected_submitted jsonb;
    expected_handling text;
    active_base boolean;
    takes_back boolean;
BEGIN
    IF TG_OP='DELETE' THEN
        SELECT * INTO response FROM public.stewardship_submission WHERE id=OLD.submission_id;
        IF TG_TABLE_NAME='stewardship_submission_receipt'
           AND to_jsonb(OLD)->>'outbox_id' IS NOT NULL
           AND NOT public.stewardship_cleanup_effect_v1('submission_receipts',OLD.id)
        THEN RAISE EXCEPTION 'Receipt deliveries require journaled cleanup' USING ERRCODE='23514'; END IF;
        IF FOUND AND public.stewardship_test_response_cleanup_v1(response.mode,response.rehearsal_epoch_id) THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION 'Response detail deletion requires its retention owner' USING ERRCODE='23514';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid()
        AND locktype='advisory' AND classid=736220 AND objid=1 AND objsubid=2
        AND mode='ExclusiveLock' AND granted) THEN
        RAISE EXCEPTION 'Response detail requires ordered admission' USING ERRCODE='23514';
    END IF;
    IF TG_TABLE_NAME <> 'stewardship_proposed_change' OR TG_OP='INSERT' THEN
        SELECT * INTO response FROM public.stewardship_submission WHERE id=NEW.submission_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Response detail has no immutable parent' USING ERRCODE='23514';
        END IF;
    END IF;
    IF TG_TABLE_NAME='stewardship_submission_receipt' THEN
        IF TG_OP <> 'INSERT' THEN
            RAISE EXCEPTION 'Receipt intent is immutable' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_TABLE_NAME='stewardship_proposed_change' THEN
        IF TG_OP='INSERT' THEN
            IF NEW.entity_kind='member' AND NEW.field IN (
                'prefix','first_name','middle_name','last_name','suffix','nickname','maiden_name',
                'birth_date','gender','email','home_phone','mobile_phone','work_phone','marital_status','language',
                'moved_household','deceased_status','death_date')
               AND (response.answers->'members') OPERATOR(pg_catalog.?) NEW.entity_key
               AND (response.answers#>ARRAY['members',NEW.entity_key]) OPERATOR(pg_catalog.?) NEW.field THEN
                expected_submitted := response.answers#>ARRAY['members',NEW.entity_key,NEW.field];
                IF NEW.field='death_date' AND expected_submitted='null'::jsonb THEN
                    RAISE EXCEPTION 'Omitted terminal date cannot request source clearing' USING ERRCODE='23514';
                END IF;
                -- The live ParishSoft API test (#1596): a death date leaves
                -- the Member Active, so it is By hand with the deceased
                -- status, and no value can be cleared, so an answer that
                -- removes one (JSON null or "") is By hand too. The live
                -- gender test (#1603): a gender PUT is accepted but never
                -- changes the Member, so gender is By hand.
                expected_handling := CASE WHEN NEW.field IN ('prefix','suffix','gender','marital_status','moved_household','deceased_status','death_date')
                    OR expected_submitted IN ('null'::jsonb,'""'::jsonb)
                    THEN 'manual' ELSE 'api' END;
                source_field := public.stewardship_response_field_source_v1(
                    response.validation_source_id,response.family_id,NEW.entity_key,NEW.field);
            ELSIF NEW.entity_kind='proposed_member' AND NEW.field='new_member'
                  AND (response.answers->'proposed_members') OPERATOR(pg_catalog.?) NEW.entity_key THEN
                expected_submitted := response.answers#>ARRAY['proposed_members',NEW.entity_key];
                expected_handling := 'manual';
                source_field := jsonb_build_object('available',false,'value',NULL);
            ELSIF NEW.entity_kind='family' AND NEW.field IN ('home_address','mailing_address','email_opt_out') THEN
                expected_submitted := response.answers#>ARRAY['family',NEW.field];
                -- Family addresses cannot be read back from ParishSoft, so
                -- a write could not be confirmed: every Family field is By
                -- hand (#1596).
                expected_handling := 'manual';
                source_field := public.stewardship_response_household_source_v1(
                    response.validation_source_id,response.family_id,NEW.entity_key,NEW.field);
            ELSE
                RAISE EXCEPTION 'Proposal field has no admitted response owner' USING ERRCODE='23514';
            END IF;
            -- An answer set back to ParishSoft's value over one Staff entered
            -- there since it was read (#3281): ParishSoft may hold the entered
            -- value by now, so the answer is a change To review, not an
            -- unchanged value (below). It is By hand, as the entry was.
            -- responses/proposals.py makes the same row.
            takes_back := source_field->'available'='true'::jsonb
                AND public.stewardship_response_comparison_v1(NEW.field,expected_submitted)
                    IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(NEW.field,source_field->'value')
                AND EXISTS (SELECT 1 FROM public.stewardship_census_entry_taken_back_v1(
                    response.id,NEW.entity_kind,NEW.entity_key,NEW.field));
            IF takes_back THEN
                expected_handling := 'manual';
            END IF;
            IF coalesce(NEW.submitted_value,'null'::jsonb) IS DISTINCT FROM expected_submitted
                OR NEW.actor_id IS DISTINCT FROM response.family_id
                OR NEW.current_source_id IS DISTINCT FROM response.validation_source_id
                OR NEW.handling IS DISTINCT FROM expected_handling THEN
                RAISE EXCEPTION 'Proposal differs from its immutable response' USING ERRCODE='23514';
            END IF;
            IF NEW.execution NOT IN ('pending','conflict') OR NEW.superseded_by_id IS NOT NULL THEN
                RAISE EXCEPTION 'New proposal cannot mint execution outcomes' USING ERRCODE='23514';
            END IF;
            IF source_field IS NULL OR source_field IS DISTINCT FROM
                jsonb_build_object('available',NEW.current_available,'value',NEW.current_value)
            THEN
                RAISE EXCEPTION 'Proposal comparison differs from its validation source' USING ERRCODE='23514';
            END IF;
            -- Terminal/date work may survive an intervening response that has
            -- no active source Member to display. Mirror the Family namespace
            -- and latest-record selection used by effective.proposal_index.
            -- So may an open change ParishSoft already holds that the Family
            -- answered again unchanged (strict phase order, #1895): it stays
            -- on its earlier response while each later census response gives
            -- its answer, the newest change for the field and still open.
            SELECT candidate.* INTO predecessor FROM public.stewardship_proposed_change candidate
            JOIN public.stewardship_submission earlier ON earlier.id=candidate.submission_id
            JOIN public.stewardship_submission prior ON prior.id=response.prior_submission_id
            WHERE earlier.family_id=response.family_id AND earlier.campaign_id=response.campaign_id
              AND earlier.mode=response.mode
              AND earlier.rehearsal_epoch_id IS NOT DISTINCT FROM response.rehearsal_epoch_id
              AND earlier.family_version<=prior.family_version
              AND (earlier.id=public.stewardship_response_census_anchor_v1(prior.id) OR (NEW.entity_kind='member'
                   AND NEW.field IN ('moved_household','deceased_status','death_date'))
                   -- A change the prior census response, drawn as the reviewed
                   -- form (#1705), showed and left as shown, the Family's answer or
                   -- a reviewer's Edit (#1909): it stays on its earlier response,
                   -- and effective.proposal_index finds it for the next response
                   -- (_shown_still_answered), so a response not drawn as the
                   -- reviewed form carries it or replaces it.
                   OR EXISTS (SELECT 1 FROM public.stewardship_submission shown_census
                       CROSS JOIN LATERAL jsonb_array_elements(shown_census.shown_items) shown
                       CROSS JOIN LATERAL (SELECT shown_census.answers #> CASE NEW.entity_kind
                             WHEN 'family' THEN ARRAY['family',NEW.field]
                             WHEN 'member' THEN ARRAY['members',NEW.entity_key,NEW.field]
                             ELSE ARRAY['proposed_members',NEW.entity_key] END AS value) given
                       WHERE shown_census.id=public.stewardship_response_census_anchor_v1(prior.id)
                         AND shown_census.reviewed_view
                         AND shown->>'stream'='census' AND shown->>'item'=candidate.id::text
                         AND candidate.execution NOT IN ('cancelled','superseded')
                         AND CASE shown->>'shown'
                             WHEN 'baseline' THEN true
                             WHEN 'family' THEN given.value IS NOT NULL
                                 AND public.stewardship_response_comparison_v1(NEW.field,given.value)
                                     IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(NEW.field,candidate.submitted_value)
                             WHEN 'reviewer' THEN given.value IS NOT NULL AND EXISTS (
                                 SELECT 1 FROM public.stewardship_proposal_review edit
                                 JOIN public.stewardship_proposed_change edited ON edited.id=edit.proposal_id
                                 JOIN public.stewardship_submission edited_response
                                     ON edited_response.id=edited.submission_id
                                 WHERE edit.id::text=shown->>'decision' AND edit.admin_value_set
                                   AND ROW(edited.entity_kind,edited.entity_key,edited.field)
                                       =ROW(candidate.entity_kind,candidate.entity_key,candidate.field)
                                   AND edited_response.family_id=shown_census.family_id
                                   AND public.stewardship_response_comparison_v1(NEW.field,edit.admin_value)
                                       IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(NEW.field,given.value))
                             ELSE false END)
                   OR candidate.id=(SELECT newest.id FROM (
                           SELECT kept.id, kept.execution, kept.submitted_value
                           FROM public.stewardship_proposed_change kept
                           JOIN public.stewardship_submission kept_response ON kept_response.id=kept.submission_id
                           JOIN public.stewardship_submission kept_prior ON kept_prior.id=prior.id
                           WHERE kept_response.family_id=kept_prior.family_id
                             AND kept_response.campaign_id=kept_prior.campaign_id
                             AND kept_response.mode=kept_prior.mode
                             AND kept_response.rehearsal_epoch_id IS NOT DISTINCT FROM kept_prior.rehearsal_epoch_id
                             AND kept_response.family_version<=kept_prior.family_version
                             AND ROW(kept.entity_kind,kept.entity_key,kept.field)=ROW(NEW.entity_kind,NEW.entity_key,NEW.field)
                           ORDER BY kept_response.family_version DESC LIMIT 1) newest
                       JOIN public.stewardship_submission kept_census
                           ON kept_census.id=public.stewardship_response_census_anchor_v1(prior.id)
                       CROSS JOIN LATERAL (SELECT kept_census.answers #> CASE NEW.entity_kind
                             WHEN 'family' THEN ARRAY['family',NEW.field]
                             ELSE ARRAY['members',NEW.entity_key,NEW.field] END AS value) given
                       WHERE NEW.entity_kind IN ('family','member')
                         AND newest.execution NOT IN ('published','resolved_upstream','resolved_external','cancelled','superseded')
                         AND given.value IS NOT NULL
                         AND public.stewardship_response_comparison_v1(NEW.field,given.value)
                             IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(NEW.field,newest.submitted_value)))
              AND ROW(candidate.entity_kind,candidate.entity_key,candidate.field)=ROW(NEW.entity_kind,NEW.entity_key,NEW.field)
            ORDER BY earlier.family_version DESC LIMIT 1;
            -- A response drawn as the reviewed form (#1705) never carries a
            -- decision: a new row there is an item the Family changed again
            -- or a new one, To review against the baseline at this submit.
            carries_intent := FOUND AND NOT response.reviewed_view
                AND predecessor.execution NOT IN ('published','resolved_upstream','resolved_external','cancelled','superseded') AND (
                public.stewardship_response_comparison_v1(NEW.field,NEW.submitted_value)
                IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(NEW.field,predecessor.submitted_value));
            expected_baseline := source_field;
            IF carries_intent THEN
                expected_baseline := jsonb_build_object('available',predecessor.baseline_available,'value',predecessor.baseline_value);
                -- An approval resting on an Administrator's accepted
                -- ParishSoft value (#528, ADM-09.03) is not carried, as the
                -- accepted value itself is not: the new row is compared with
                -- the Family's baseline again and goes back to To review.
                active_base := EXISTS (SELECT 1 FROM public.stewardship_proposal_review base
                    WHERE base.proposal_id=predecessor.id AND base.accepted_base
                      AND base.accepted_source_id=predecessor.current_source_id
                      AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposal_review later
                          WHERE later.proposal_id=base.proposal_id
                            AND later.expected_version>base.expected_version
                            AND later.expected_version<predecessor.version
                            AND later.decision<>'approved'));
                IF ROW(NEW.decision,NEW.admin_value_set,NEW.admin_value)
                    IS DISTINCT FROM ROW(CASE WHEN active_base AND predecessor.decision='approved'
                        THEN 'unreviewed' ELSE predecessor.decision END,
                        predecessor.admin_value_set,predecessor.admin_value) THEN
                    RAISE EXCEPTION 'Proposal review state requires the same prior intent' USING ERRCODE='23514';
                END IF;
            ELSIF NEW.decision <> 'unreviewed' OR NEW.admin_value_set OR NEW.admin_value IS NOT NULL THEN
                RAISE EXCEPTION 'New proposal review state must be unreviewed' USING ERRCODE='23514';
            END IF;
            IF expected_baseline IS DISTINCT FROM jsonb_build_object('available',NEW.baseline_available,'value',NEW.baseline_value) THEN
                RAISE EXCEPTION 'Proposal baseline requires exact source or prior intent' USING ERRCODE='23514';
            END IF;
            submitted_key := public.stewardship_response_comparison_v1(NEW.field,NEW.submitted_value);
            baseline_key := public.stewardship_response_comparison_v1(NEW.field,NEW.baseline_value);
            current_key := public.stewardship_response_comparison_v1(NEW.field,NEW.current_value);
            IF ((NEW.current_available AND submitted_key IS NOT DISTINCT FROM current_key)
                OR (NOT NEW.current_available AND submitted_key IS NULL)
                OR (NEW.baseline_available AND submitted_key IS NOT DISTINCT FROM baseline_key))
               -- Except a change the parish added (#2008) that a response
               -- drawn as the reviewed form edited back to ParishSoft's
               -- value: its 'parish' entry names this Family's addition for
               -- this field, not withdrawn, with another value. The Family
               -- turned the added value down, which goes to review (the
               -- Administrator's decision 2); responses/proposals.py makes
               -- the same row.
               AND NOT (response.reviewed_view AND EXISTS (
                   SELECT 1 FROM jsonb_array_elements(response.shown_items) shown
                   JOIN public.stewardship_census_addition addition ON addition.id::text=shown->>'item'
                   WHERE shown->>'stream'='census' AND shown->>'shown'='parish'
                     AND ROW(shown->>'entity',shown->>'key',shown->>'field')
                         =ROW(NEW.entity_kind,NEW.entity_key,NEW.field)
                     AND ROW(addition.entity_kind,addition.entity_key,addition.field)
                         =ROW(NEW.entity_kind,NEW.entity_key,NEW.field)
                     AND addition.family_id=response.family_id
                     AND NOT EXISTS (SELECT 1 FROM public.stewardship_census_addition_resolution step
                         WHERE step.addition_id=addition.id AND step.action='withdrawn')
                     AND public.stewardship_response_comparison_v1(NEW.field,addition.value)
                         IS DISTINCT FROM submitted_key))
               -- And except an answer that takes back an entered one (above).
               AND NOT coalesce(takes_back,false)
            THEN
                RAISE EXCEPTION 'Unchanged values cannot create actionable proposals' USING ERRCODE='23514';
            END IF;
            expected_execution := CASE
                WHEN NEW.current_available AND (NOT NEW.baseline_available OR current_key IS DISTINCT FROM baseline_key)
                THEN 'conflict' ELSE 'pending' END;
            IF NEW.execution <> expected_execution THEN
                RAISE EXCEPTION 'Proposal execution differs from its derived merge state' USING ERRCODE='23514';
            END IF;
        ELSE
            -- A final change never changes, except a change Entered by hand
            -- that the web login marks again over Entered incorrectly
            -- (#1737); a change Entered by hand, Updated in ParishSoft or
            -- Already in ParishSoft whose terminal step the web login undoes
            -- with Back to review (#1840): the web branch below admits each
            -- only with its paired resolution row, whose own guard checks the
            -- actor, the state and the note; and an Updated in ParishSoft
            -- change a refresh finds ParishSoft no longer holds (#1749),
            -- which moves to conflict only with its paired refresh check
            -- (below), never through the web login.
            IF (OLD.execution IN ('published','resolved_upstream','resolved_external','cancelled','superseded')
                    AND NOT (OLD.execution='resolved_external' AND current_user='pk_stewardship_web')
                    AND NOT (OLD.execution IN ('published','resolved_upstream')
                        AND current_user='pk_stewardship_web')
                    AND NOT (OLD.execution='published' AND NEW.execution='conflict'
                        AND current_user<>'pk_stewardship_web'))
                OR (to_jsonb(NEW)-ARRAY['current_available','current_value','current_source_id','admin_value_set','admin_value','decision','execution','superseded_by_id','version','updated_at'])
                    IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['current_available','current_value','current_source_id','admin_value_set','admin_value','decision','execution','superseded_by_id','version','updated_at'])
            THEN
                RAISE EXCEPTION 'Proposal history and terminal outcomes are immutable' USING ERRCODE='23514';
            END IF;
            -- An Updated in ParishSoft change becomes a Conflict (#1749) only
            -- with the refresh check the promotion recorded for it at its
            -- version, whose own guard checked ParishSoft's value against
            -- the snapshot and the change: the change takes that value and
            -- snapshot. The worker's reconciliation branch below then
            -- requires the fenced, pinned source and returns the decision
            -- to review. The web login's undo (#1840) is checked by its own
            -- branch below instead.
            IF OLD.execution='published' AND current_user<>'pk_stewardship_web' AND NOT EXISTS (
                SELECT 1 FROM public.stewardship_refresh_check k
                WHERE k.proposal_id=OLD.id AND k.item_version=OLD.version
                  AND k.outcome='conflict' AND k.snapshot_id=NEW.current_source_id
                  AND NEW.current_available
                  AND k.observed=jsonb_build_object('available',true,'value',NEW.current_value))
            THEN
                RAISE EXCEPTION 'An updated change becomes a Conflict only with its refresh check' USING ERRCODE='23514';
            END IF;
            IF current_user='pk_stewardship_worker'
               AND NEW.current_source_id IS NOT DISTINCT FROM OLD.current_source_id THEN
                -- ParishSoft publication (#528, BG-09): with the source
                -- reference unchanged (reconciliation always changes it),
                -- the worker changes only the execution, and only as the
                -- confirmed plan and its outcomes say. It queues an approved
                -- automatic Member change at the version its plan recorded,
                -- in a confirmed Production plan whose entity is unfinished,
                -- while the system is in Production mode and the live
                -- publication lease's task is running; it then publishes it
                -- when the entity's latest outcome is published, or returns
                -- it to pending or failed when that outcome is invalidated.
                -- The publication check also marks it Updated in ParishSoft
                -- (published, nothing written; #1890) when its plan, recorded
                -- in this transaction, found the value already in
                -- ParishSoft. It queues a change only while the
                -- current data lists its Member as an active, living Member
                -- of the change's Family (#1738, #1749), as preflight and the
                -- worker check before they read or write.
                IF ROW(NEW.current_available,NEW.current_value,NEW.admin_value_set,
                       NEW.admin_value,NEW.decision,NEW.superseded_by_id)
                   IS DISTINCT FROM
                   ROW(OLD.current_available,OLD.current_value,OLD.admin_value_set,
                       OLD.admin_value,OLD.decision,OLD.superseded_by_id)
                   OR NOT (
                   (OLD.execution IN ('pending','failed') AND NEW.execution='queued'
                       AND OLD.decision='approved' AND OLD.handling='api' AND OLD.entity_kind='member'
                       AND public.stewardship_member_source_status_v1(
                           (SELECT current_source.snapshot_id
                               FROM public.stewardship_source_current current_source
                               WHERE current_source.singleton),
                           OLD.entity_key,
                           (SELECT listed_family.family_duid
                               FROM public.stewardship_submission listed_response
                               JOIN public.stewardship_family_campaign listed_family
                                   ON listed_family.id=listed_response.family_id
                               WHERE listed_response.id=OLD.submission_id))='current'
                       AND EXISTS (SELECT 1 FROM public.stewardship_publication_field f
                           JOIN public.stewardship_publication_entity e ON e.id=f.entity_id
                           JOIN public.stewardship_publication_plan p ON p.id=e.plan_id
                           JOIN public.stewardship_publication_confirmation c ON c.plan_id=p.id
                           WHERE f.proposal_id=OLD.id AND f.proposal_version=OLD.version AND f.outcome='write'
                             AND e.planned_sha256 IS NOT NULL AND NOT p.testing
                             AND NOT EXISTS (SELECT 1 FROM public.stewardship_publication_outcome o
                                 WHERE o.entity_id=e.id AND o.result IN ('published','invalidated')))
                       AND EXISTS (SELECT 1 FROM public.stewardship_system_configuration
                           WHERE mode='production')
                       AND EXISTS (SELECT 1 FROM public.stewardship_source_lease l
                           JOIN public.stewardship_task_run t ON t.id=l.owner_id
                           WHERE l.singleton AND l.phase='publication'
                             AND l.expires_at>clock_timestamp() AND t.state='running'
                             AND t.fence=l.task_fence AND t.worker_id=l.worker_id
                             AND t.lease_expires_at>clock_timestamp()))
                   OR (OLD.execution='queued' AND NEW.execution IN ('published','pending','failed')
                       -- Only the plan that queued it settles it: the latest
                       -- confirmed plan writing it at that version, since an
                       -- earlier one (invalidated without queueing) had to
                       -- finish before a later one could be confirmed.
                       AND (SELECT latest.result FROM public.stewardship_publication_field f
                           JOIN public.stewardship_publication_entity e ON e.id=f.entity_id
                           JOIN public.stewardship_publication_confirmation c ON c.plan_id=e.plan_id
                           LEFT JOIN LATERAL (SELECT o.result FROM public.stewardship_publication_outcome o
                               WHERE o.entity_id=f.entity_id ORDER BY o.attempt DESC LIMIT 1) latest ON true
                           WHERE f.proposal_id=OLD.id AND f.proposal_version=OLD.version-1
                             AND f.outcome='write'
                           ORDER BY c.created_at DESC, c.id DESC LIMIT 1)
                       IS NOT DISTINCT FROM CASE WHEN NEW.execution='published'
                           THEN 'published' ELSE 'invalidated' END)
                   -- The publication check (#528, ADM-09): a Production-mode
                   -- plan recorded in this same transaction found the value
                   -- already in ParishSoft, so the change is Updated in
                   -- ParishSoft (published) at the next version and nothing
                   -- is written; the refresh then confirms it after that step,
                   -- as every update (#1890, strict phase order; it was
                   -- resolved upstream, Confirmed at once, before). The plan
                   -- guard stamps created_at with transaction_timestamp(), so a
                   -- plan committed earlier never matches; published is
                   -- terminal: only the web login's Back to review (#1840,
                   -- with its resolution row) undoes the mark.
                   OR (OLD.execution IN ('pending','failed') AND NEW.execution='published'
                       AND OLD.decision='approved' AND OLD.handling='api' AND OLD.entity_kind='member'
                       AND EXISTS (SELECT 1 FROM public.stewardship_publication_field f
                           JOIN public.stewardship_publication_entity e ON e.id=f.entity_id
                           JOIN public.stewardship_publication_plan p ON p.id=e.plan_id
                           WHERE f.proposal_id=OLD.id AND f.proposal_version=OLD.version
                             AND f.outcome='already_in_parishsoft'
                             AND NOT p.testing AND p.created_at=transaction_timestamp())))
                THEN
                    RAISE EXCEPTION 'Proposal publication requires its confirmed plan and outcome' USING ERRCODE='23514';
                END IF;
            ELSIF current_user='pk_stewardship_worker' THEN
                -- Strict phase order (#1890): a refresh confirms a change only
                -- after its step, so reconciliation resolves upstream only a
                -- change an update run has queued; an open change ParishSoft
                -- already holds keeps its stage (To review, Ready, To enter by
                -- hand) with ParishSoft's value stored on it.
                IF NEW.execution NOT IN ('pending','conflict','resolved_upstream','cancelled')
                   OR (NEW.execution='resolved_upstream' AND OLD.execution<>'queued')
                   OR NEW.current_source_id=OLD.current_source_id
                   OR NOT public.stewardship_response_source_owner_v1(NEW.current_source_id)
                   OR NOT EXISTS (SELECT 1 FROM public.stewardship_source_pin
                       WHERE snapshot_id=NEW.current_source_id AND parent_kind='submission'
                         AND parent_id=NEW.submission_id AND expires_at IS NULL)
                THEN
                    RAISE EXCEPTION 'Proposal reconciliation requires fenced protected source' USING ERRCODE='23514';
                END IF;
                -- Reconciliation changes the source reference only when
                -- ParishSoft's value changed, so an Administrator's accepted
                -- value at the old reference (#528, ADM-09.03) is stale now.
                -- An approval resting on it goes back to To review while the
                -- change stays open. A queued change keeps its approval (the
                -- publish worker owns it then); its plan, merged against the
                -- Family's baseline again, can only meet a conflict. (The
                -- CASE is in parentheses: an IF condition ends at its first
                -- THEN outside them.)
                -- An Updated in ParishSoft change a refresh found
                -- ParishSoft no longer holds (#1749) goes back to To
                -- review too: its approval is decided again, never carried
                -- by a later refresh or the Family's same answer back
                -- into force over the undo in ParishSoft. Nothing else
                -- here changes the decision.
                -- Strict phase order (#1890) leaves a change ParishSoft
                -- caught up with open (pending) instead of resolving it
                -- upstream, and then nothing is left to write, so the stale
                -- base protects nothing: an approval kept over a Conflict
                -- keeps its stage (Ready, To enter by hand). The worker's
                -- merge says when ParishSoft holds the carried value, as it
                -- chose resolved_upstream before; this guard, which cannot
                -- compare field values canonically, admits the kept
                -- approval only on a pending outcome whose ParishSoft value
                -- moved off the baseline, which every caught-up value does
                -- unless the reviewer's Edit is the baseline value itself.
                IF NEW.decision IS DISTINCT FROM (CASE WHEN OLD.execution='published'
                       THEN 'unreviewed' WHEN OLD.decision='approved'
                       AND OLD.execution IN ('pending','failed')
                       AND NEW.execution IN ('pending','conflict')
                       AND EXISTS (SELECT 1 FROM public.stewardship_proposal_review base
                    WHERE base.proposal_id=OLD.id AND base.accepted_base
                      AND base.accepted_source_id=OLD.current_source_id
                      AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposal_review later
                          WHERE later.proposal_id=base.proposal_id
                            AND later.expected_version>base.expected_version
                            AND later.expected_version<OLD.version
                            AND later.decision<>'approved'))
                       THEN 'unreviewed' ELSE OLD.decision END)
                   AND NOT (OLD.execution<>'published' AND NEW.decision=OLD.decision
                       AND NEW.execution='pending' AND NEW.current_available
                       AND (OLD.admin_value_set
                           OR NEW.current_value IS DISTINCT FROM OLD.baseline_value))
                THEN
                    RAISE EXCEPTION 'Proposal reconciliation must return a stale accepted approval to review' USING ERRCODE='23514';
                END IF;
            ELSIF current_user='pk_stewardship_web' THEN
                -- A Staff or Administrator resolution (#528) is admitted only
                -- with its paired history row, whose own guard checked the
                -- actor, the campaign and the starting state: it changes the
                -- execution (entered) or the decision (ignored, reopened),
                -- nothing else, and advances the version by one. Any other
                -- web change must be a replacement by a later Family response,
                -- which never changes the decision and never resolves a change
                -- upstream (strict phase order, #1895: an unchanged answer
                -- keeps a change ParishSoft already holds, and an answer set
                -- back withdraws one). A change Entered by hand
                -- takes only a resolution (#1737): Entered by hand again keeps
                -- it entered. Back to review (reopened) of a terminal step
                -- (#1840: Entered by hand, Updated in ParishSoft, Already in
                -- ParishSoft) makes it pending, open to reconciliation again,
                -- with the decision behind the step kept: approved, also for
                -- a change that Entered by hand accepted in one step (decision
                -- 2, unreviewed until now), and unreviewed for a change
                -- ParishSoft already held that nobody approved (To review).
                -- Reopening an Ignore keeps the execution (AND binds before
                -- OR).
                IF NOT EXISTS (
                    SELECT 1 FROM public.stewardship_proposal_resolution r
                    WHERE r.proposal_id=OLD.id AND r.expected_version=OLD.version
                      AND NEW.version=OLD.version+1
                      AND ROW(NEW.current_available,NEW.current_value,NEW.current_source_id,
                              NEW.admin_value_set,NEW.admin_value,NEW.superseded_by_id)
                          IS NOT DISTINCT FROM
                          ROW(OLD.current_available,OLD.current_value,OLD.current_source_id,
                              OLD.admin_value_set,OLD.admin_value,OLD.superseded_by_id)
                      AND CASE r.action
                          WHEN 'entered' THEN NEW.execution='resolved_external'
                              AND NEW.decision=OLD.decision
                          WHEN 'ignored' THEN NEW.decision='ignored'
                              AND NEW.execution=OLD.execution
                              AND OLD.execution NOT IN ('resolved_external','published','resolved_upstream')
                          WHEN 'reopened' THEN NEW.decision='unreviewed'
                              AND NEW.execution=OLD.execution
                              AND OLD.execution NOT IN ('resolved_external','published','resolved_upstream')
                              OR (OLD.execution IN ('resolved_external','published','resolved_upstream')
                                  AND NEW.execution='pending'
                                  AND NEW.decision=(CASE WHEN OLD.execution='resolved_upstream'
                                      AND OLD.decision<>'approved' THEN 'unreviewed' ELSE 'approved' END))
                          ELSE false END)
                   -- An Administrator's review of an Automatic change (#528,
                   -- ADM-09) is admitted the same way, only with its paired
                   -- review row, whose own guard checked the actor, the
                   -- campaign and the starting state: the decision and the
                   -- edit fields become exactly what the row records, nothing
                   -- else changes, and the version advances by one. A review
                   -- that resolves a conflict (ADM-09.03, the row accepts
                   -- ParishSoft's current value) also moves it from conflict to
                   -- pending; a decision review that takes a resolved change
                   -- (an active accepted base) away from approved undoes that,
                   -- putting it back to conflict; every other review keeps the
                   -- execution.
                   -- An entered change takes neither a review nor a Family's
                   -- replacement (#1737), nor does an updated or already
                   -- held one the web login may now undo (#1840).
                   AND (OLD.execution IN ('resolved_external','published','resolved_upstream') OR (NOT EXISTS (
                    SELECT 1 FROM public.stewardship_proposal_review v
                    WHERE v.proposal_id=OLD.id AND v.expected_version=OLD.version
                      AND NEW.version=OLD.version+1
                      AND ROW(NEW.decision,NEW.admin_value_set,NEW.admin_value)
                          IS NOT DISTINCT FROM ROW(v.decision,v.admin_value_set,v.admin_value)
                      AND ROW(NEW.current_available,NEW.current_value,NEW.current_source_id,
                              NEW.superseded_by_id)
                          IS NOT DISTINCT FROM
                          ROW(OLD.current_available,OLD.current_value,OLD.current_source_id,
                              OLD.superseded_by_id)
                      AND CASE WHEN v.accepted_base
                          THEN OLD.execution='conflict' AND NEW.execution='pending'
                          WHEN v.decision<>'approved' AND EXISTS (SELECT 1 FROM public.stewardship_proposal_review base
                    WHERE base.proposal_id=OLD.id AND base.accepted_base
                      AND base.accepted_source_id=OLD.current_source_id
                      AND NOT EXISTS (SELECT 1 FROM public.stewardship_proposal_review later
                          WHERE later.proposal_id=base.proposal_id
                            AND later.expected_version>base.expected_version
                            AND later.expected_version<OLD.version
                            AND later.decision<>'approved'))
                          THEN NEW.execution='conflict'
                          ELSE NEW.execution=OLD.execution END)
                   AND (NEW.decision<>OLD.decision
                   OR NEW.execution NOT IN ('superseded','cancelled')
                   OR NOT EXISTS (
                       SELECT 1 FROM public.stewardship_submission later
                       JOIN public.stewardship_family_form_baseline baseline ON baseline.id=later.baseline_id
                       JOIN public.stewardship_submission earlier ON earlier.id=OLD.submission_id
                       WHERE baseline.state='open'
                         AND later.family_id=earlier.family_id AND later.campaign_id=earlier.campaign_id
                         AND later.mode=earlier.mode
                         AND later.rehearsal_epoch_id IS NOT DISTINCT FROM earlier.rehearsal_epoch_id
                         AND later.family_version>earlier.family_version
                         AND (((public.stewardship_response_census_anchor_v1(later.prior_submission_id)=earlier.id OR (OLD.entity_kind='member'
                              AND OLD.field IN ('moved_household','deceased_status','death_date')))
                         AND OLD.id=(
                             SELECT candidate.id FROM public.stewardship_proposed_change candidate
                             JOIN public.stewardship_submission history ON history.id=candidate.submission_id
                             JOIN public.stewardship_submission prior ON prior.id=later.prior_submission_id
                             WHERE history.family_id=later.family_id AND history.campaign_id=later.campaign_id
                               AND history.mode=later.mode
                               AND history.rehearsal_epoch_id IS NOT DISTINCT FROM later.rehearsal_epoch_id
                               AND history.family_version<=prior.family_version
                               AND (history.id=public.stewardship_response_census_anchor_v1(prior.id) OR (OLD.entity_kind='member'
                                    AND OLD.field IN ('moved_household','deceased_status','death_date')))
                               AND ROW(candidate.entity_kind,candidate.entity_key,candidate.field)=
                                   ROW(OLD.entity_kind,OLD.entity_key,OLD.field)
                             ORDER BY history.family_version DESC LIMIT 1))
                           -- An open change ParishSoft already holds, which
                           -- the Family answered again unchanged, stays on its
                           -- earlier response (#1895): the predecessor lookup
                           -- above finds it the same way.
                           OR OLD.id=(SELECT newest.id FROM (
                                   SELECT kept.id, kept.execution, kept.submitted_value
                                   FROM public.stewardship_proposed_change kept
                                   JOIN public.stewardship_submission kept_response ON kept_response.id=kept.submission_id
                                   JOIN public.stewardship_submission kept_prior ON kept_prior.id=later.prior_submission_id
                                   WHERE kept_response.family_id=kept_prior.family_id
                                     AND kept_response.campaign_id=kept_prior.campaign_id
                                     AND kept_response.mode=kept_prior.mode
                                     AND kept_response.rehearsal_epoch_id IS NOT DISTINCT FROM kept_prior.rehearsal_epoch_id
                                     AND kept_response.family_version<=kept_prior.family_version
                                     AND ROW(kept.entity_kind,kept.entity_key,kept.field)=ROW(OLD.entity_kind,OLD.entity_key,OLD.field)
                                   ORDER BY kept_response.family_version DESC LIMIT 1) newest
                               JOIN public.stewardship_submission kept_census
                                   ON kept_census.id=public.stewardship_response_census_anchor_v1(later.prior_submission_id)
                               CROSS JOIN LATERAL (SELECT kept_census.answers #> CASE OLD.entity_kind
                                     WHEN 'family' THEN ARRAY['family',OLD.field]
                                     ELSE ARRAY['members',OLD.entity_key,OLD.field] END AS value) given
                               WHERE OLD.entity_kind IN ('family','member')
                                 AND newest.execution NOT IN ('published','resolved_upstream','resolved_external','cancelled','superseded')
                                 AND given.value IS NOT NULL
                                 AND public.stewardship_response_comparison_v1(OLD.field,given.value)
                                     IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(OLD.field,newest.submitted_value))
                           -- A change the prior census response, drawn as the reviewed
                           -- form (#1705), showed and left as shown, the Family's answer or
                           -- a reviewer's Edit (#1909): it stays on its earlier response,
                           -- and effective.proposal_index finds it for the next response
                           -- (_shown_still_answered), so a response not drawn as the
                           -- reviewed form carries it or replaces it.
                           OR EXISTS (SELECT 1 FROM public.stewardship_submission shown_census
                               CROSS JOIN LATERAL jsonb_array_elements(shown_census.shown_items) shown
                               CROSS JOIN LATERAL (SELECT shown_census.answers #> CASE OLD.entity_kind
                                     WHEN 'family' THEN ARRAY['family',OLD.field]
                                     WHEN 'member' THEN ARRAY['members',OLD.entity_key,OLD.field]
                                     ELSE ARRAY['proposed_members',OLD.entity_key] END AS value) given
                               WHERE shown_census.id=public.stewardship_response_census_anchor_v1(later.prior_submission_id)
                                 AND shown_census.reviewed_view
                                 AND shown->>'stream'='census' AND shown->>'item'=OLD.id::text
                                 AND OLD.execution NOT IN ('cancelled','superseded')
                                 AND CASE shown->>'shown'
                                     WHEN 'baseline' THEN true
                                     WHEN 'family' THEN given.value IS NOT NULL
                                         AND public.stewardship_response_comparison_v1(OLD.field,given.value)
                                             IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(OLD.field,OLD.submitted_value)
                                     WHEN 'reviewer' THEN given.value IS NOT NULL AND EXISTS (
                                         SELECT 1 FROM public.stewardship_proposal_review edit
                                         JOIN public.stewardship_proposed_change edited ON edited.id=edit.proposal_id
                                         JOIN public.stewardship_submission edited_response
                                             ON edited_response.id=edited.submission_id
                                         WHERE edit.id::text=shown->>'decision' AND edit.admin_value_set
                                           AND ROW(edited.entity_kind,edited.entity_key,edited.field)
                                               =ROW(OLD.entity_kind,OLD.entity_key,OLD.field)
                                           AND edited_response.family_id=shown_census.family_id
                                           AND public.stewardship_response_comparison_v1(OLD.field,edit.admin_value)
                                               IS NOT DISTINCT FROM public.stewardship_response_comparison_v1(OLD.field,given.value))
                                     ELSE false END)
                           -- A reviewed form (#1705) names each change it
                           -- showed, which a Family that left it as shown kept
                           -- on its earlier response: such a change, on any
                           -- earlier response, is the one the new answer
                           -- replaces or withdraws.
                           OR (later.reviewed_view AND EXISTS (
                               SELECT 1 FROM jsonb_array_elements(later.shown_items) shown
                               WHERE shown->>'stream'='census' AND shown->>'item'=OLD.id::text)))
                         AND (NEW.execution <> 'superseded' OR EXISTS (
                             SELECT 1 FROM public.stewardship_proposed_change successor
                             WHERE successor.id=NEW.superseded_by_id AND successor.submission_id=later.id))
                   ))))
                THEN
                    RAISE EXCEPTION 'Proposal replacement requires a new final Family response' USING ERRCODE='23514';
                END IF;
            END IF;
        END IF;
    ELSIF TG_TABLE_NAME='stewardship_additional_information' THEN
        IF NEW.text IS DISTINCT FROM response.answers->>'additional_information'
            OR length(NEW.text)>5000 OR btrim(NEW.text)='' THEN
            RAISE EXCEPTION 'Follow-up requires the submitted text' USING ERRCODE='23514';
        END IF;
        IF TG_OP='UPDATE' AND (
            (to_jsonb(NEW)-ARRAY['disposition','replacement_id','follow_up_needed','followed_up_at','version','updated_at'])
                IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['disposition','replacement_id','follow_up_needed','followed_up_at','version','updated_at'])
            OR (OLD.disposition <> 'current_actionable' AND ROW(NEW.disposition,NEW.replacement_id) IS DISTINCT FROM ROW(OLD.disposition,OLD.replacement_id))
        ) THEN
            RAISE EXCEPTION 'Follow-up text and disposition history are immutable' USING ERRCODE='23514';
        END IF;
    END IF;
    IF TG_OP='UPDATE' THEN
        IF NEW.version <> OLD.version+1 THEN
            RAISE EXCEPTION 'Response detail must advance its version' USING ERRCODE='23514';
        END IF;
        NEW.updated_at := clock_timestamp();
    END IF;
    RETURN NEW;
END;
$$;

-- Refuse to commit unless the new reading is there with its invoker's rights,
-- the derived guard has both changes and is still the trigger on proposed
-- changes, and it kept its owner, grants, rights and settings.
DO $check$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_census_entry_taken_back_v1(uuid,text,text,text)')
          AND NOT p.prosecdef AND p.provolatile='s'
          AND p.proconfig=ARRAY['search_path=pg_catalog, public, pg_temp']
          AND strpos(p.prosrc,'newer.generation>known.generation')>0
          AND strpos(p.prosrc,'chosen.value IS DISTINCT FROM typed.value')>0) THEN
        RAISE EXCEPTION 'Migration 0244: the entered value taken back is not read as declared';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_response_derived_guard_v1()')
          AND strpos(p.prosrc,'stewardship_census_entry_taken_back_v1(')>0
          AND strpos(p.prosrc,'AND NOT coalesce(takes_back,false)')>0) THEN
        RAISE EXCEPTION 'Migration 0244: the census guard does not admit an answer taken back';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t
        WHERE t.tgrelid='public.stewardship_proposed_change'::regclass AND t.tgenabled='O'
          AND t.tgfoid=to_regprocedure('public.stewardship_response_derived_guard_v1()')) THEN
        RAISE EXCEPTION 'Migration 0244: the census guard is not the trigger on proposed changes';
    END IF;
    IF current_setting('stewardship.migration_0244_acl', true) IS DISTINCT FROM (
        SELECT coalesce(p.proacl::text,'default')||'/'||coalesce(p.proconfig::text,'')
            ||'/'||p.proowner::regrole::text||'/'||p.prosecdef::text||'/'||p.provolatile::text
        FROM pg_proc p
        WHERE p.oid=to_regprocedure('public.stewardship_response_derived_guard_v1()')) THEN
        RAISE EXCEPTION 'Migration 0244: the replaced function lost or changed its owner, grants or settings';
    END IF;
END
$check$;
