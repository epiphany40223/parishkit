---
title: Memberships to renew
audience: staff
group: page
summary: Renew the Ministry memberships Families kept, in ParishSoft.
pages: [memberships_to_renew]
roles: [administrator, staff]
phase: after
---

This list has a row for each Member and Ministry a Family kept on the
form: everything it did not ask to leave. Use it after the campaign to set a
new end date in ParishSoft for each one. Joins and leaves are on
[Ministry requests](page:ministry_report) instead.

Each row shows the end date ParishSoft has now, from its last
refresh. The list is shown for every campaign that asks about Ministries.
It matters only to a parish whose memberships end each year; for one whose
memberships have no end date, nearly every row says **No end date**.

## Which memberships are listed {#which}

- Only the Ministries on the form. A membership in a Ministry the campaign
  does not ask about is not listed, though it may lapse too. Nor is one in a
  Ministry that was removed from the campaign when the Family last submitted,
  even if it was added back.
- Only the roles that count as active in
  [Campaign settings](help:campaign-settings#active-roles). A membership the
  form did not show, because its role doesn't count, is not listed.
- A Family's latest answer decides what it kept. If it answers again, or
  you enter its paper card, its rows follow the new answer.
- A Member with two roles in one Ministry has one row. Its end date is the
  later one, so renewing either role counts.
- A Family that answers after a membership's end date has passed has no row
  for it: the form no longer showed it. Asking to join again is on
  [Ministry requests](page:ministry_report).

## Renew the memberships {#renew}

1. Leave **Status** on **To renew**. To work one Ministry at a time, choose
   it in **Ministry**, and choose **Apply filters**.
2. In ParishSoft, set the new end date for each row, or add a new row that
   starts when the old one ends.
3. After the next refresh, those rows move to **Renewed**.

A Family's rows are together, so you can do a Family at a time. To keep a
copy to work from, download the list as CSV, XLSX or PDF.

If a list is too long for a PDF, the site says so: choose XLSX or CSV, or narrow
the filters.

## What Status means {#status}

Each row compares the end date ParishSoft has now with the one it had when
the Family first answered.

- **To renew**: ParishSoft's end date is not later yet. These are the only
  rows that need you.
- **Renewed**: ParishSoft now has a later end date, or none. A later answer
  from the Family does not undo this.
- **No end date**: the membership had no end date when the Family answered,
  so there is nothing to renew.
- **Role no longer counts**: ParishSoft still has the membership, but only
  in a role that no longer counts as active. Nothing to renew unless the
  role changes back.
- **Member gone**: ParishSoft no longer has the Member as an active Member
  of that Family: they moved to another Family, died or were made inactive,
  or the Family is no longer in ParishSoft. Nothing to renew.

Any later date counts as renewed. A date set before the Family first
answered does not: it was already there when they answered. Each **Status**
choice shows how many rows it has.

## A membership says Not in ParishSoft {#gone}

ParishSoft stops sending a membership once its end date has passed. Its row
stays at **To renew**, and its end date says **Not in ParishSoft**. Renew it
in ParishSoft as usual. If you ended it on purpose, the row stays at **To
renew**: you can leave it.

## In Testing mode {#testing}

While the site is in [Testing mode](help:glossary#testing-mode) and the
campaign has a Testing rehearsal, the list shows that rehearsal's answers,
and a notice above the table says so. A rehearsal answer given before the
end dates were changed in ParishSoft shows those rows as **Renewed**.

## Related {#related}

- [After the campaign: renew memberships](help:after-the-campaign#renew)
- [Ministry requests](help:ministry-requests)
- [Questions](help:questions)
