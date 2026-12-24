"""How many of the campaign's Ministries have no leader, for Home (#3801).

A Ministry counts exactly when the Ministries page's Leaders by Ministry tab
says "No leader in ParishSoft" (``ministry_leaders.ministry_rows``): it is in
the campaign, the current ParishSoft data lists it, and no active Member of
an active Family holds one of the campaign's Ministry leader roles on its
current roster. A leader with no usable email is still a leader there, so
such a Ministry is not counted here, though Ministry requests' Leaders column
calls it "No leader". A Ministry gone from ParishSoft is not counted either:
the tab does not list it, and Home's ParishSoft Ministry changes names it.

The tab reads its leaders through a definer that writes an audit event, so
Home, which is drawn often and reads in a read-only snapshot, cannot use it.
This asks only for a number, from records the web login may already read. It
repeats the conditions of ``stewardship_ministry_leaders_at_v1`` that say who
leads (without the email address), and a PostgreSQL test holds it to the tab.
That definition also asks each Ministry's record for ``catalog_present``, which
is left out here: a refresh writes it true for every Ministry it stores.
"""

import json

from django.db import connection, transaction

from parishkit.stewardship.campaigns.configuration import MINISTRY_LEADER_ROLES

# Requests can wait for a decision, or soon will: after the close too, when
# those already sent are still being decided and late answers may add more. A
# draft's Ministries and leader roles are still being chosen.
STATES = frozenset({"scheduled", "active", "closed"})

# The leaders definition's own shape: the campaign's roster rows parsed once,
# their few distinct labels compared once, and only the leaders looked up.
# SQL supplies the default leader roles and how role names are compared.
COUNT_SQL = """
WITH pointer AS MATERIALIZED (
    SELECT snapshot_id FROM public.stewardship_source_current WHERE singleton
), roster AS MATERIALIZED (
    SELECT payload.member_key, payload.ministry_key,
        payload.canonical::jsonb AS doc
    FROM public.stewardship_snapshot_roster rm
    JOIN public.stewardship_source_roster payload ON payload.id=rm.payload_id
    WHERE rm.snapshot_id=(SELECT snapshot_id FROM pointer)
      AND payload.ministry_key=ANY(%(ministries)s)
), labels AS MATERIALIZED (
    SELECT DISTINCT roster.doc->>'ministryRoleName' AS label FROM roster
), leader_labels AS MATERIALIZED (
    SELECT labels.label FROM labels
    WHERE public.stewardship_ministry_leader_role_key_v1(labels.label) IN (
        SELECT public.stewardship_ministry_leader_role_key_v1(role.name)
        FROM jsonb_array_elements_text(
            public.stewardship_ministry_leader_roles_v1(%(roles)s::jsonb)
        ) role(name))
), held AS MATERIALIZED (
    SELECT DISTINCT roster.member_key, roster.ministry_key
    FROM roster
    JOIN leader_labels ON leader_labels.label=roster.doc->>'ministryRoleName'
    WHERE roster.doc->'schema_version'='1'::jsonb
      AND roster.doc->'current'='true'::jsonb
), led AS MATERIALIZED (
    SELECT DISTINCT held.ministry_key
    FROM held
    JOIN public.stewardship_snapshot_member mm
        ON mm.snapshot_id=(SELECT snapshot_id FROM pointer)
       AND mm.source_key=held.member_key
    JOIN public.stewardship_source_member member ON member.id=mm.payload_id
    JOIN public.stewardship_snapshot_family fm
        ON fm.snapshot_id=(SELECT snapshot_id FROM pointer)
       AND fm.source_key=member.family_key
    JOIN public.stewardship_source_family family ON family.id=fm.payload_id
    WHERE member.canonical::jsonb->'schema_version'='1'::jsonb
      AND family.canonical::jsonb->'schema_version'='1'::jsonb
      AND member.canonical::jsonb->'active'='true'::jsonb
      AND family.canonical::jsonb->'active'='true'::jsonb
)
SELECT count(*)
FROM public.stewardship_snapshot_ministry tm
WHERE tm.snapshot_id=(SELECT snapshot_id FROM pointer)
  AND tm.source_key=ANY(%(ministries)s)
  AND NOT EXISTS (SELECT 1 FROM led WHERE led.ministry_key=tm.source_key)
"""


def ministries_without_leader(campaign):
    """How many of ``campaign``'s Ministries have no leader in ParishSoft.

    One query, and none unless the campaign is scheduled, open or closed and
    asks about Ministries. The caller first checks that ParishSoft data has
    been loaded: before that there is nobody to call missing.
    """
    if campaign is None or campaign.state not in STATES:
        return 0
    values = campaign.active_configuration.values
    ministries = values.get("ministry_duids") or []
    if "ministry" not in values["modules"] or not ministries:
        return 0
    # Only the roles, so the campaign's other settings are not sent along;
    # without a saved list SQL answers its default.
    roles = {
        key: value for key, value in values.items() if key == MINISTRY_LEADER_ROLES
    }
    # No JIT, as in the leaders definition (migration 0254): a current-snapshot
    # pointer with no statistics can inflate the estimate until PostgreSQL
    # compiles this small read. As in statistics_selection, savepoint=False
    # joins Home's snapshot, so the setting ends with that transaction.
    with transaction.atomic(savepoint=False), connection.cursor() as cursor:
        cursor.execute("SET LOCAL jit = off")
        cursor.execute(
            COUNT_SQL,
            {
                "ministries": [str(duid) for duid in ministries],
                "roles": json.dumps(roles),
            },
        )
        return cursor.fetchone()[0]
