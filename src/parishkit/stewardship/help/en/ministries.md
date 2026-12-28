---
title: Ministries
audience: staff
group: page
summary: See the Ministries in the latest ParishSoft data, and who leads them.
pages: [ministries]
roles: [administrator]
phase: any
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/ministries-leaders.html
  - src/parishkit/stewardship/accounts/templates/stewardship/ministries-catalog.html
  - src/parishkit/stewardship/accounts/templates/stewardship/ministries-by-ministry.html
---

This page lists the Ministries in the newest ParishSoft data and who leads
them. It changes nothing. It has three tabs:

- Catalog: every Ministry, and whether it is in the current campaign. Families
  see the campaign's Ministries that ParishSoft still lists.
- Leaders: each person ParishSoft names as a leader of this campaign's
  Ministries, with the Ministries they lead, and each Ministry leader user who
  leads none.
- Leaders by Ministry: each of this campaign's Ministries with its leaders,
  whether each one is a user, and how many Ministries have no leader.

## Who leads a Ministry {#leaders}

A leader is someone with one of the Ministry leader roles chosen in [Campaign
settings](page:campaign_settings), on that Ministry in ParishSoft. To change
who leads, change the role in ParishSoft; it shows here after the next
refresh. A leader can sign in only once they are a user: import them on
[Users](page:users).

If ParishSoft names no leaders, give each leader their role in ParishSoft and
refresh. Then [choose that role in Campaign
settings](help:campaign-settings#leader-roles). For many leaders at once,
see “Name many leaders” in the help of [Users](page:users).

## A leader is missing {#missing}

The two leader tabs here, and Leaders to add on [Users](page:users), show a
leader when all of this was true at the last full refresh:

- Their role on the Ministry is one of the campaign's
  [Ministry leader roles](help:campaign-settings#leader-roles).
- The role has started and hasn't ended. A role with neither a start date nor
  an end date doesn't count.
- The Member and their Family are active.
- The Ministry is in this campaign.

Correct what is wrong, then [refresh](page:source_refresh) if you changed
ParishSoft. Dates are judged on the day of the refresh, so a role that starts
tomorrow appears after a refresh tomorrow.

Leaders to add also leaves out leaders who are users already, and those with
[no usable email](help:ministries#email).

## Ministries with no leader {#none}

Once the campaign is scheduled, its panel on Home counts the Ministries marked
“No leader in ParishSoft” in Leaders by Ministry. It still does after the
campaign closes, because requests may still wait. Staff or an Administrator
decides them.

A leader is lost when their role in ParishSoft ends or is removed, for example
at the end of a year. If that was a mistake, correct the role in ParishSoft.
If the Ministry has no leader on purpose, there is nothing to do. The count on
Home stays.

## A Ministry renamed or made again {#again}

To rename a Ministry, change its name in ParishSoft; don't delete it. If it was
made again, refresh, add the new one in [Campaign
settings](page:campaign_settings), then remove the old one. On [Ministry
requests](page:ministry_report), **Edit** the old one's open requests to the new
one. Its rows in [Memberships to renew](help:memberships-to-renew) stay: ignore
them once the Members are in the new one.

That list leaves out the new one for Families that submitted before you added
it. If your Ministry memberships end each year,
[look for those in ParishSoft](help:memberships-to-renew#added).

## Leaders with no usable email {#email}

A leader whose ParishSoft contact record has no usable email address can't
sign in or be imported until one is added in ParishSoft. Both tabs name them
so you can fix them.

Leaders shows “No usable email in ParishSoft” as their email, and Leaders by
Ministry says “no usable email” after their name. There, a Ministry ends with
“No leader with a usable email in ParishSoft” when none of its leaders has
one, “No leader is a user” when none is a user, or “No leader in ParishSoft”
when ParishSoft lists none.

## Related {#related}

- [Before the campaign: choose Ministries and Share options](help:before-the-campaign#choices)
- [During the campaign: help Ministry leaders](help:during-the-campaign#leaders)
