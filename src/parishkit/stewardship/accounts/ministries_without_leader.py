"""Who leads the campaign's Ministries, as numbers only (#3801).

Home counts the Ministries with no leader and the new leaders who aren't users
yet (``home_leader_counts``), and the review of changed Ministry leader roles
counts whom the change touches (``leader_role_effect``). With nobody to import,
Users' Leaders to add asks whether anybody leads at all
(``roles_nobody_holds``, #3891). All ask the one ``LED`` below.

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
The review can't ask the definition either: it reads a stored configuration,
and the roles under review are not stored yet. ``LED`` asks only for numbers,
from records the web login may already read. It repeats the conditions of
``stewardship_ministry_leaders_at_v1`` that say who leads (without the email
address), and PostgreSQL tests hold it to the tab and to that definition.
That definition also asks each Ministry's record for ``catalog_present``, which
is left out here: a refresh writes it true for every Ministry it stores.
Home's new leaders (#4064) add the address, as Leaders to add reads it
(``stewardship_leaders_without_user_v1``), and tests hold them to that tab.
"""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple

from django.db import connection, transaction

from parishkit.stewardship.campaigns.configuration import MINISTRY_LEADER_ROLES
from parishkit.stewardship.source.ministry_catalog import WINDOW

# Requests can wait for a decision, or soon will: after the close too, when
# those already sent are still being decided and late answers may add more. A
# draft's Ministries and leader roles are still being chosen.
STATES = frozenset({"scheduled", "active", "closed"})
# A new leader needs a user in a draft too: that is when the parish enters them.
IMPORT_STATES = STATES | {"draft"}

# The leaders definition's own shape: the campaign's roster rows parsed once,
# their few distinct labels compared once, and only the leaders looked up.
# SQL supplies the default leader roles and how role names are compared.
# Each ask is a campaign's leader roles and Ministries (``_ask``), numbered from
# 1, so one statement, on one snapshot, can compare two of them.
LED = """
WITH pointer AS MATERIALIZED (
    SELECT snapshot_id FROM public.stewardship_source_current WHERE singleton
), ask AS MATERIALIZED (
    SELECT item.number, item.value->'roles' AS roles,
        item.value->'ministries' AS ministries
    FROM jsonb_array_elements(%(asks)s::jsonb)
        WITH ORDINALITY item(value, number)
), roster AS MATERIALIZED (
    SELECT payload.member_key, payload.ministry_key,
        payload.canonical::jsonb AS doc, payload.source_key
    FROM public.stewardship_snapshot_roster rm
    JOIN public.stewardship_source_roster payload ON payload.id=rm.payload_id
    WHERE rm.snapshot_id=(SELECT snapshot_id FROM pointer)
      AND payload.ministry_key=ANY(%(ministries)s)
), labels AS MATERIALIZED (
    SELECT DISTINCT roster.doc->>'ministryRoleName' AS label FROM roster
), leader_labels AS MATERIALIZED (
    SELECT ask.number, labels.label FROM ask CROSS JOIN labels
    WHERE public.stewardship_ministry_leader_role_key_v1(labels.label) IN (
        SELECT public.stewardship_ministry_leader_role_key_v1(role.name)
        FROM jsonb_array_elements_text(
            public.stewardship_ministry_leader_roles_v1(ask.roles)
        ) role(name))
), held AS MATERIALIZED (
    -- roles: the keys of the leader roles themselves. Each names a Member, a
    -- Ministry, a role, an event and a start date, and outlives other edits.
    SELECT ask.number, roster.member_key, roster.ministry_key,
        array_agg(roster.source_key) AS roles
    FROM roster
    JOIN leader_labels ON leader_labels.label=roster.doc->>'ministryRoleName'
    JOIN ask ON ask.number=leader_labels.number
       AND ask.ministries ? roster.ministry_key
    WHERE roster.doc->'schema_version'='1'::jsonb
      AND roster.doc->'current'='true'::jsonb
    GROUP BY ask.number, roster.member_key, roster.ministry_key
), led AS MATERIALIZED (
    SELECT held.number, held.member_key, held.ministry_key, held.roles
    FROM held
    JOIN public.stewardship_snapshot_ministry tm
        ON tm.snapshot_id=(SELECT snapshot_id FROM pointer)
       AND tm.source_key=held.ministry_key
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
), unled AS MATERIALIZED (
    SELECT ask.number, tm.source_key AS ministry_key
    FROM ask
    JOIN public.stewardship_snapshot_ministry tm
        ON tm.snapshot_id=(SELECT snapshot_id FROM pointer)
       AND ask.ministries ? tm.source_key
    WHERE NOT EXISTS (SELECT 1 FROM led
        WHERE led.number=ask.number AND led.ministry_key=tm.source_key)
)
"""
# Home's two numbers in one statement; ``ask`` has one row. ``fresh`` counts
# people, not addresses. The stored versions of a record tell what is new: a
# refresh stores one only when it differs from every earlier one.
#
# ``waiting`` are the leaders with a usable address, as Leaders to add reads it,
# and no address that is a user's. Two things together make one of them old:
# ``led_before``, a leader role they hold was already current before ``new_since``;
# and ``reachable_before``, a version of their contact record from then had a
# usable address and none that is a user's. One with a user's address says that
# they could sign in, until the address changed in ParishSoft.
HOME_SQL = (
    LED
    + """, source AS MATERIALIZED (
    SELECT snapshot.id, snapshot.organization_id
    FROM pointer
    JOIN public.stewardship_source_snapshot snapshot ON snapshot.id=pointer.snapshot_id
), people AS MATERIALIZED (
    SELECT DISTINCT member_key FROM led
), users AS MATERIALIZED (
    SELECT DISTINCT rule.email
    FROM public.stewardship_system_configuration runtime
    JOIN public.stewardship_address_rule rule
        ON rule.configuration_id=runtime.active_configuration_id
), addresses AS MATERIALIZED (
    SELECT people.member_key, contact.id AS version, contact.id=cm.payload_id AS in_use,
        contact.created_at<%(new_since)s AS before,
        lower(btrim(listed.value->>'value')) AS email
    FROM source CROSS JOIN people
    JOIN public.stewardship_snapshot_contact cm
        ON cm.snapshot_id=source.id AND cm.source_key='member:' || people.member_key
    JOIN public.stewardship_source_contact contact
        ON contact.organization_id=source.organization_id
       AND contact.source_key=cm.source_key
       AND (contact.id=cm.payload_id OR contact.created_at<%(new_since)s)
    CROSS JOIN LATERAL jsonb_array_elements(contact.canonical::jsonb->'emails')
        listed(value)
    WHERE contact.canonical::jsonb->'schema_version'='1'::jsonb
      AND listed.value->'valid'='true'::jsonb
      AND jsonb_typeof(listed.value->'value')='string'
      AND length(btrim(listed.value->>'value')) BETWEEN 3 AND 254
), versions AS MATERIALIZED (
    SELECT addresses.member_key, addresses.in_use, addresses.before,
        count(users.email)=0 AS no_user
    FROM addresses LEFT JOIN users ON users.email=addresses.email
    GROUP BY addresses.member_key, addresses.version, addresses.in_use,
        addresses.before
), waiting AS (
    SELECT member_key FROM versions WHERE in_use AND no_user
), reachable_before AS (
    SELECT member_key FROM versions WHERE before AND no_user
), earlier_roles AS MATERIALIZED (
    -- On its own, so that a plan made before the table has statistics parses each
    -- version once, not once for every pair it compares.
    SELECT led.member_key, earlier.canonical
    FROM source CROSS JOIN led CROSS JOIN LATERAL unnest(led.roles) held_role(key)
    JOIN public.stewardship_source_roster earlier
        ON earlier.organization_id=source.organization_id
       AND earlier.source_key=held_role.key
    WHERE earlier.created_at<%(new_since)s
), led_before AS (
    SELECT member_key FROM earlier_roles
    WHERE canonical::jsonb->'current'='true'::jsonb
), fresh AS (
    SELECT member_key FROM waiting
    EXCEPT
    (SELECT member_key FROM reachable_before
     INTERSECT SELECT member_key FROM led_before)
)
SELECT (SELECT count(*) FROM unled), (SELECT count(*) FROM fresh)
"""
)
# The leader roles, and whether anybody holds one of them. ``ask`` has one row.
HELD_SQL = (
    LED
    + """SELECT public.stewardship_ministry_leader_roles_v1(ask.roles)::text,
    EXISTS (SELECT 1 FROM led)
FROM ask
"""
)
# No row before the first ParishSoft data. ``either`` counts a person's
# Ministries under the two asks together: more than ``after`` is a loss, more
# than ``before`` a gain, and somebody who exchanges Ministries has both.
EFFECT_SQL = (
    LED
    + """, people AS (
    SELECT count(*) FILTER (WHERE number=1) AS before,
        count(*) FILTER (WHERE number=2) AS after,
        count(DISTINCT ministry_key) AS either
    FROM led GROUP BY member_key
), totals AS (
    SELECT count(*) FILTER (WHERE either>after) AS losing,
        count(*) FILTER (WHERE after=0) AS losing_all,
        count(*) FILTER (WHERE either>before) AS gaining
    FROM people
)
SELECT snapshot.promoted_at, totals.losing, totals.losing_all, totals.gaining,
    (SELECT count(*) FROM unled WHERE number=1),
    (SELECT count(*) FROM unled WHERE number=2)
FROM pointer
JOIN public.stewardship_source_snapshot snapshot ON snapshot.id=pointer.snapshot_id
CROSS JOIN totals
"""
)
# How long the review waits for each statement of its count. The review holds
# the work-order lock, and it can do without these numbers.
EFFECT_SECONDS = 2


def asks_about_ministries(values):
    """Whether anybody can lead a Ministry: a current campaign that asks.

    ``values`` are the current campaign's settings, or None without one.
    """
    return values is not None and "ministry" in values["modules"]


class HomeCounts(NamedTuple):
    """Ministries with no leader in ParishSoft, and new leaders without a user."""

    leaderless: int = 0
    new_leaders: int = 0


def home_leader_counts(campaign, now):
    """Home's two numbers on who leads ``campaign``'s Ministries.

    ``new_leaders`` are people on Users' Leaders to add who came there with a
    refresh in the ``WINDOW`` before ``now``, the week for which Home shows
    ParishSoft's Ministry changes too (#4064). The site can't record that a
    parish leaves a leader out on purpose, so the line on Home must end by
    itself. A draft has no ``leaderless``.

    One query, and none without a current campaign that asks about Ministries
    or once it is archived. The caller first checks that ParishSoft data has
    been loaded: before that there is nobody to call missing.
    """
    if campaign is None or campaign.state not in IMPORT_STATES:
        return HomeCounts()
    values = campaign.active_configuration.values
    if "ministry" not in values["modules"] or not values.get("ministry_duids"):
        return HomeCounts()
    counts = HomeCounts(*_read(HOME_SQL, values, new_since=now - WINDOW))
    return counts if campaign.state in STATES else counts._replace(leaderless=0)


def roles_nobody_holds(campaign):
    """``campaign``'s leader roles when no Member leads one of its Ministries.

    The role names, or None when somebody leads one or the campaign doesn't ask
    about Ministries. One query. Before the first ParishSoft data nobody leads.
    """
    if campaign is None:
        return None
    values = campaign.active_configuration.values
    if "ministry" not in values["modules"]:
        return None
    roles, held = _read(HELD_SQL, values)
    return None if held else json.loads(roles)


@dataclass(frozen=True)
class LeaderRoleEffect:
    """What a change does to who leads the campaign's Ministries.

    People are ParishSoft Members: ``losing`` at least one Ministry, of those
    ``losing_all`` who lead none any more, and ``gaining`` at least one. Somebody
    can be both losing and gaining. ``unled_before`` and ``unled_after`` count the
    campaign's Ministries with no leader, as Home does.
    """

    as_of: datetime
    losing: int
    losing_all: int
    gaining: int
    unled_before: int
    unled_after: int


def leader_role_effect(before, after):
    """What changing the campaign's values does to its leaders, in numbers.

    ``before`` and ``after`` are its values now and as reviewed. One query, on
    the current ParishSoft data; None when no data has been loaded. Raises
    ``DatabaseError`` when it fails or takes longer than ``EFFECT_SECONDS``, and
    leaves the caller's transaction usable. Its savepoint is always rolled back:
    it holds only a read, and a rollback also puts back the settings, which a
    released savepoint would leave on for the rest of the transaction.
    """
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL statement_timeout = '{EFFECT_SECONDS}s'")
        row = _read(EFFECT_SQL, before, after)
        transaction.set_rollback(True)
    return None if row is None else LeaderRoleEffect(*row)


def _ask(values):
    """What ``LED`` needs of a campaign's values, and nothing else of them.

    Without a saved list of leader roles SQL answers its default. A campaign
    that doesn't ask about Ministries has no Ministry leaders.
    """
    asks = "ministry" in values["modules"]
    ministries = (values.get("ministry_duids") or []) if asks else []
    return {
        "roles": {
            key: value for key, value in values.items() if key == MINISTRY_LEADER_ROLES
        },
        "ministries": [str(duid) for duid in ministries],
    }


def _read(sql, *campaigns, **more):
    """The one row of ``sql`` for these campaign values, or None.

    ``more`` are its other parameters.
    """
    asks = [_ask(values) for values in campaigns]
    # No JIT, as in the leaders definition (migration 0254): a current-snapshot
    # pointer with no statistics can inflate the estimate until PostgreSQL
    # compiles this small read. As in statistics_selection, savepoint=False
    # joins the caller's transaction (Home's snapshot, the review's savepoint),
    # and the setting ends with it.
    with transaction.atomic(savepoint=False), connection.cursor() as cursor:
        cursor.execute("SET LOCAL jit = off")
        cursor.execute(
            sql,
            {
                "ministries": sorted(
                    {duid for ask in asks for duid in ask["ministries"]}
                ),
                "asks": json.dumps(asks),
            }
            | more,
        )
        return cursor.fetchone()
