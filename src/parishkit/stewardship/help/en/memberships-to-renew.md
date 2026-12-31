---
title: Memberships to renew
audience: staff
group: page
summary: Renew the Ministry memberships Families kept, in ParishSoft.
pages: [memberships_to_renew]
roles: [administrator, staff]
phase: after
---

This list has a row for each Member and Ministry that a Family kept on the
form, or that the Member keeps because you ignored the request to leave. Use it
after the campaign to set a new end date in ParishSoft for each one. Joins and
leaves are on [Ministry requests](page:ministry_report).

Each row shows the end date ParishSoft has now, from its last
refresh. The list is shown for every campaign that asks about Ministries.
It matters only to a parish whose memberships end each year; for one whose
memberships have no end date, nearly every row says **No end date**.

## Which memberships are listed {#which}

The memberships that have no row are in
[a file of their own](help:memberships-to-renew#others).

- Only the Ministries on the form. A membership in a Ministry the campaign
  does not ask about is not listed, though it may lapse too. Nor is one in a
  Ministry that was on none of the Family's forms, such as one that
  [was added later](help:memberships-to-renew#added).
- Only the roles that count as active in
  [Campaign settings](help:campaign-settings#active-roles). A membership the
  form did not show, because its role doesn't count, is not listed.
- The last answer whose form showed a membership decides. If the Family answers
  again, or you enter its paper card, the memberships that the new form shows
  follow the new answer.
- What a Family kept stays on this list until somebody renews it or the Family
  says otherwise. If the Family answers again after the end date, its form no
  longer shows the membership, so the row stays. **Answered** is then the time of
  the earlier answer.
- Your decision on a request to leave counts too. An accepted one, or one you
  added, has no row. If you edited it into another Ministry, the first Ministry
  is listed and the other is not. An ignored one is listed as **To renew**.
- A Member the Family reported as moved or deceased has rows only while you
  haven't accepted that on [Census changes](page:census_changes): **Leave to
  review** until you decide, and **To renew** once you ignore it.
- A Member with two roles in one Ministry has one row. Its end date is the
  later one, so renewing either role counts.
- A Family that first answers after a membership's end date has passed has no
  row for it.
- If the Family asks to join again, that is on
  [Ministry requests](page:ministry_report) and has no row here, also once you
  ignore it, unless you edit it into another Ministry. If the Family takes that
  back, or now says
  that the Member can't participate, the row is at **Leave to review**.
- A confirmed leave has no row, unless ParishSoft has the Member in the Ministry
  again: then it is at **Leave to review**.

## Renew the memberships {#renew}

1. Leave **Status** on **To renew**. To work one Ministry at a time, choose
   it in **Ministry**, and choose **Apply filters**.
2. In ParishSoft, change the end date of the membership that is there, for each
   row.
3. After the next refresh, those rows move to **Renewed**.

Add a second membership, starting when the old one ends, only if ParishSoft
doesn't let you change the date. With many second ones, the number of memberships
falls sharply when the old ones end, and the site may
[refuse the refresh](help:memberships-to-renew#gone).

If several people renew, give each their own Ministries. A row can't be marked as
typed: it stays at **To renew** until the next refresh, and somebody else could
type it again.

A Family's rows are together, so you can do a Family at a time. You can also
[work from a downloaded list](help:review-lists#paper). Its ParishSoft status column
marks a [Family that left the campaign](help:glossary#left-campaign), as the mark
beside the name does here.

If a list is too long for a PDF, the site says so: choose XLSX or CSV, or narrow
the filters.

## What Status means {#status}

Each row compares the end date ParishSoft has now with the one it had when
the Family first answered.

- **To renew**: ParishSoft's end date is not later yet. Renew these. If you
  entered a membership during the campaign and its end date is already right,
  leave it. One that already lasted to the end of the commitment period when the
  Family first answered needs nothing either.
- **Leave to review**: don't renew it yet: somebody must decide whether the
  Member leaves. A confirmed leave is here too if ParishSoft has the Member in
  the Ministry again, whatever the end date. See [Decide a leave](help:memberships-to-renew#leave).
- **Renewed**: ParishSoft now has a later end date, or none. A later answer
  from the Family does not undo this. A membership you entered after the Family
  first answered is here too, if it lasts to the end of the
  [commitment period](help:glossary#commitment-period).
- **No end date**: the membership had no end date when the Family answered,
  so there is nothing to renew.
- **Role no longer counts**: ParishSoft still has the membership, but only
  in a role that no longer counts as active. Nothing to renew unless the
  role changes back.
- **Member gone**: ParishSoft no longer has the Member as an active Member
  of that Family: they moved to another Family, died or were made inactive,
  or the Family is no longer in ParishSoft. Nothing to renew, unless they
  [moved to another Family](help:memberships-to-renew#moved).

Any later date counts as renewed, even one before the end of the commitment
period. So set the final date, not one you will have to change again. A date set
before the Family first answered does not count: it was already there when they
answered. Each **Status** choice shows how many rows it has.

## Decide a leave {#leave}

For a row at **Leave to review**, find the request on
[Ministry requests](page:ministry_report) before the end date, or on
[Census changes](page:census_changes) if the Family reported that the Member
moved or died. Ignore it, and the row moves to **To renew**, or to **Renewed** or
**No end date** if there is nothing to renew. Accept it, and the row goes away.

Some requests are already accepted, entered or confirmed. The Family chose to
continue since, or ParishSoft has the Member in the Ministry again, for example
because a change of many end dates also extended a membership you had ended.

Ask the Family, send the request back to To review, then decide it again. An
entered or confirmed one goes back to To enter by hand first: send it back once
more. If the Member leaves, end the membership in ParishSoft again too, and
choose **Entered** on the request's row.

If there is no request, ask the Family. Then add the leave on
[Ministry requests](page:ministry_report): the row goes away. If the Member
stays, send that leave back to To review and ignore it.

You can't add a leave for a Ministry that was removed from the campaign. Its rows
stay here: leave them alone. To keep them out of the way, choose one of the other
Ministries in **Ministry** and work one at a time.

## A Ministry added while the campaign was open {#added}

A Family that submitted before the Ministry was on the form wasn't asked about
it. The list has no row for its Members in that Ministry, until it submits again.
Before the end date:

1. Renew that Ministry's rows on this list, and decide those at **Leave to
   review**.
2. Export the [memberships that aren't on this list](help:memberships-to-renew#others).
   The Ministry's Members whom the list left out are there, each with the reason.
3. For each one who isn't leaving, ask the Family or decide yourself, and set
   the new end date.

## A Member moved to another Family {#moved}

A Member moves when you merge two Family records, or when they get a record of
their own. If the Family they are in now submits after the next refresh and
before the end date, work from its rows. One you had already renewed may still
say **To renew** there: leave it.

If that Family doesn't submit by then, renew before the end date. If the Family
reported the move and you accepted that, the list has no rows for the Member:
their Ministries are among the
[memberships that aren't on this list](help:memberships-to-renew#others).

Otherwise their old rows are at **Member gone**, and stay there even once
renewed. Finish the campaign doesn't count them.

1. Set **Status** to **Member gone**, and choose **Apply filters**. Choose the
   heading **Member** to find a person, or **Family DUID** to find the old
   record, whose name may be missing.
2. Leave a row whose **End date in ParishSoft** is already the new date, or
   says **No end date**.
3. On [Ministry requests](page:ministry_report), set **Members** to No longer in
   ParishSoft. If the Member had asked to leave and nobody decided it, ask the
   Family first.
4. Look the Member up in ParishSoft. If they moved, check the membership there
   and set its new end date. If they died or were made inactive, there is
   nothing to renew.

## Memberships that aren't on this list {#others}

Other memberships may end too, such as those of Families that didn't answer. The
line above the filters counts them, and the buttons below the list export them. The
file has each Member and Ministry, the start and end date, and why there is no row:

- The Member isn't active, or the Family isn't in the campaign.
- The Member is leaving the Ministry: a request to leave was accepted.
- The campaign doesn't ask about this Ministry.
- The role doesn't count as active, by the
  [Campaign settings](help:campaign-settings#active-roles).
- The Family reported the Member as moved or deceased, and you accepted that.
- The Family hasn't answered about Ministries.
- It wasn't on the form that the Family answered. For example, the membership or
  the Ministry was added later.

If more than one is true, the file gives the first of these. The parish decides
whether to renew any of them.

It counts each membership that ends before the last day of the
[commitment period](help:glossary#commitment-period), or within a year if the
campaign has none. The filters don't change it. If the Family answers and keeps a
membership, that one moves to this list.

If a Member has two roles in one Ministry, the later end date counts. A role that
doesn't count as active is looked at only if the Member has no other there.

Export the file before the memberships end, if you may need it later. Then
ParishSoft stops sending them, and after the next refresh the site can't list them.

## A membership says Not in ParishSoft {#gone}

ParishSoft stops sending a membership once its end date has passed. Its row
stays at **To renew**, and its end date says **Not in ParishSoft**. Renew it
in ParishSoft as usual.

If you ended it on purpose, choose **Add** on
[Ministry requests](page:ministry_report), add a leave for that Member and
Ministry, and choose **Entered** on its row. The membership's row here goes away,
so nobody renews it by mistake.

If all the parish's memberships end on one day, expect the refresh of the next
day to be refused, even when you renewed the whole list. If only many of them
do, it may be. This list then keeps the old end dates, and what you type isn't
shown as **Renewed**, until an Administrator has checked and accepted it.

While this goes on, a notice above the filters says that the site isn't taking in
ParishSoft's new data. It reads what you typed later, so don't type it again.

> **Ask IT:** Each day's refresh, often during the night, gives this list a new
> time, shown above it. If a refresh was due since and the time is still the old
> one, ask an Administrator to look at it. They can follow
> [Many memberships end on one day](help:system-health#memberships-end).

## In Testing mode {#testing}

While the site is in [Testing mode](help:glossary#testing-mode) and the
campaign has a Testing rehearsal, the list shows that rehearsal's answers,
and a notice above the table says so. A rehearsal answer given before the
end dates were changed in ParishSoft shows those rows as **Renewed**.

## Related {#related}

- [After the campaign: renew memberships](help:after-the-campaign#renew)
- [Ministry requests](help:ministry-requests)
- [Questions](help:questions)
