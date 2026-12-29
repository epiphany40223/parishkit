"""Home's count of Ministry memberships that end before the campaign does (#4152).

Many parishes' memberships end on one day of the year. From its end date on a
membership no longer counts (``parishsoft.ministry_membership_is_current``): the
first refresh of that day marks it so, and the Family form then shows the Member
as not in that Ministry. No page said so beforehand.

A membership here is what the form shows: an active Member of a campaign Family,
in one of the campaign's Ministries, by a current role that counts
(``campaigns.active_roles``). With several roles, or a new one that starts by the
day the old one ends (as Memberships to renew advises), the Member stays in the
Ministry until the last of them ends. Before the campaign starts nobody misses a
Member for a few days, so a new role that has begun by the first day does too,
even if it leaves a gap before that (#4170).

Only memberships still current in the data in use are counted. One that has ended
is not: ParishSoft stops sending it the day after, so a count of those would fall
by itself, as if somebody had extended them.
"""

import json
from datetime import date, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

from django.db import connection

from parishkit.stewardship.campaigns.configuration import MINISTRY_INACTIVE_ROLES

# After the close no Family sees the form. A draft counts only near its start.
STATES = frozenset({"scheduled", "active"})
# How many days before its start a draft counts too (#4170). Memberships that end
# with the year are gone from ParishSoft's data when a campaign goes live just
# after New Year; earlier, its dates and Ministries are still being chosen.
DRAFT_DAYS = 30

# Each roster row is parsed once and each of the few roles judged once. range_agg
# joins the roles that overlap or follow each other without a day between, so a
# membership ends where the stretch it is in now does. A role without dates, or that
# ends before it starts, is never current, so it has no span; range_agg skips it.
# A stretch that is over by the campaign's first day gives way to the one that holds
# that day (at most one, as stretches never overlap). The range is chosen, not its
# end: one without an end has none to compare, so it is never counted.
ENDING_SQL = """
WITH pointer AS MATERIALIZED (
    SELECT snapshot_id FROM public.stewardship_source_current WHERE singleton
), roster AS MATERIALIZED (
    SELECT parsed.member_key, parsed.ministry_key,
        coalesce(parsed.doc->'ministryRoleName','null'::jsonb) AS role,
        parsed.doc->'current'='true'::jsonb AS in_force,
        CASE WHEN parsed.starts>=parsed.ends
              OR (parsed.starts IS NULL AND parsed.ends IS NULL) THEN NULL
             ELSE daterange(parsed.starts,parsed.ends) END AS span
    FROM (
        SELECT entry.*, (entry.doc->>'startDate')::date AS starts,
            (entry.doc->>'endDate')::date AS ends
        FROM (
            SELECT payload.member_key, payload.ministry_key,
                payload.canonical::jsonb AS doc
            FROM public.stewardship_snapshot_roster rm
            JOIN public.stewardship_source_roster payload ON payload.id=rm.payload_id
            WHERE rm.snapshot_id=(SELECT snapshot_id FROM pointer)
              AND payload.ministry_key=ANY(%(ministries)s)
            OFFSET 0
        ) entry
    ) parsed
), roles AS MATERIALIZED (
    SELECT named.role FROM (SELECT DISTINCT role FROM roster) named
    WHERE public.stewardship_ministry_role_counts_v1(
        jsonb_build_object('ministryRoleName',named.role), %(roles)s::jsonb)
), held AS MATERIALIZED (
    SELECT roster.member_key, range_agg(roster.span) AS spans,
        range_agg(roster.span) FILTER (WHERE roster.in_force) AS now
    FROM roster JOIN roles ON roles.role=roster.role
    GROUP BY roster.member_key, roster.ministry_key
), ending AS MATERIALIZED (
    SELECT held.member_key, upper(kept.span) AS ends
    FROM held CROSS JOIN LATERAL unnest(held.spans) stretch
    CROSS JOIN LATERAL (
        SELECT coalesce((
            SELECT later FROM unnest(held.spans) later
            WHERE upper(stretch)<=%(first_day)s::date AND later @> %(first_day)s::date
        ), stretch) AS span
    ) kept
    WHERE stretch && held.now AND upper(kept.span)<=%(last_day)s
)
SELECT count(*), min(ending.ends)
FROM ending
JOIN public.stewardship_snapshot_member mm
    ON mm.snapshot_id=(SELECT snapshot_id FROM pointer)
   AND mm.source_key=ending.member_key
JOIN public.stewardship_source_member member ON member.id=mm.payload_id
JOIN public.stewardship_family_campaign family
    ON family.campaign_id=%(campaign)s AND family.portal_eligible
   AND family.family_duid::text=member.family_key
WHERE member.canonical::jsonb->'active'='true'::jsonb
  AND member.canonical::jsonb->'deceased'='false'::jsonb
"""


class EndingMemberships(NamedTuple):
    """How many memberships end too early, and when the first of them does.

    ``first`` is a calendar date of the parish, the first day on which that
    membership no longer counts; the day before is the last to extend it.
    """

    count: int
    first: date

    @property
    def help_url(self):
        """The help section that says what follows and what to do."""
        # Imported here: the help package imports the accounts package.
        from parishkit.stewardship.help.rendering import topic_url

        return topic_url("ministries", "ending")


def _counts(campaign, now):
    """Whether memberships that end too early matter to ``campaign`` at ``now``.

    A draft counts from ``DRAFT_DAYS`` days before its start until its end date, by
    the campaign's own days: one that is late can still go live until then.
    """
    if campaign.state != "draft":
        return campaign.state in STATES
    settings = campaign.active_configuration
    if settings.start_date is None or settings.end_date is None:
        return False
    today = now.astimezone(ZoneInfo(settings.timezone)).date()
    first = settings.start_date - timedelta(days=DRAFT_DAYS)
    return first <= today <= settings.end_date


def ending_memberships(campaign, now):
    """What Home says of ``campaign``'s memberships that end too early, or None.

    Those with an end date on or before the campaign's last day, unless a new one
    has begun by its first day and goes on from there. One query, and
    none unless the campaign is scheduled, active or a draft near its start
    (``_counts``) and asks about Ministries.
    Home asks after ``home_leader_counts``, which has turned JIT off for the
    rest of its snapshot. The caller first checks that data has been loaded.
    """
    if campaign is None or not _counts(campaign, now):
        return None
    settings = campaign.active_configuration
    values = settings.values
    if "ministry" not in values["modules"] or not values.get("ministry_duids"):
        return None
    with connection.cursor() as cursor:
        cursor.execute(
            ENDING_SQL,
            {
                "campaign": campaign.pk,
                "ministries": [str(duid) for duid in values["ministry_duids"]],
                "roles": json.dumps(
                    {MINISTRY_INACTIVE_ROLES: values.get(MINISTRY_INACTIVE_ROLES) or []}
                ),
                "first_day": settings.start_date,
                "last_day": settings.end_date,
            },
        )
        count, first = cursor.fetchone()
    return EndingMemberships(count, first) if count else None
