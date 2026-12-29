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

The campaign's panel on Home counts the Ministries marked “No leader in
ParishSoft” in Leaders by Ministry. Look at it before you go live: giving
leaders their role in ParishSoft can take days. You can go live without them.

The count stays after the campaign closes, because requests may still wait.
Staff or an Administrator decides them.

A leader is lost when their role in ParishSoft ends or is removed, for example
at the end of a year. If that was a mistake, correct the role in ParishSoft.
If the Ministry has no leader on purpose, there is nothing to do. The count on
Home stays.

## Memberships that end too early {#ending}

Home says that memberships end “too early” when their end date is on or before
the campaign's last day, even if that is before the campaign starts.

A membership no longer counts from its end date on. After the next refresh the
Family form doesn't show that the Member serves in that Ministry, so the Family
can't keep it there, only ask to join again.

From 30 days before the campaign starts, or from when you go live if that is
earlier, Home says how many there are, and the first end date. To keep them on
the form:

1. In ParishSoft, give each one an end date after the campaign's last day.
   Do it before the date Home names: the day before is the last day.
2. Then choose **Refresh now** on
   [Refresh from ParishSoft](page:source_refresh), or wait for the next refresh.
   Don't refresh first: from that date on, a refresh takes them off the form.

If memberships end each year in your parish, do this before the campaign opens.

Once a Family has answered, any later end date makes that membership's row
[Renewed](help:memberships-to-renew#status), even a date that is only meant to
last through the campaign. For such a Family, set the final date at once, or
keep your own note to renew the membership later: the list won't remind you.

Home counts Members of the campaign's Families, in its Ministries, with a
[role that counts as active](help:campaign-settings#active-roles). It doesn't
count memberships that have already ended: ParishSoft no longer sends those. Nor
does it count one that a new membership in the same Ministry replaces by the
campaign's first day, if the new one ends after the campaign's last day.

If the line goes, or its number drops, on or after the date it named and nobody
extended them, those memberships have ended. Extend them in ParishSoft all the
same. Once ParishSoft sends them again, the next refresh puts them back on the
form.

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
