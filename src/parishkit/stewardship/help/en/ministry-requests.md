---
title: Ministry requests
audience: staff
group: page
summary: Decide the requests Families made to join or leave a Ministry.
pages: [ministry_report, ministry_followup_item#request]
roles: [administrator, staff, ministry_leader]
phase: during
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/ministry-worklist-add.html
  - src/parishkit/stewardship/accounts/templates/stewardship/ministry-worklist-edit.html
  - src/parishkit/stewardship/accounts/templates/stewardship/ministry-worklist-export.html
  - src/parishkit/stewardship/accounts/templates/stewardship/ministry-worklist-filters.html
---

When a Family asks to join or leave a Ministry, the request waits here until
someone decides it. Deciding changes neither ParishSoft nor the Family's
answers. Staff enter roster changes in ParishSoft afterwards. Ministry
leaders know this page as Review in bulk.

The list includes requests from Families
[no longer in this campaign](help:glossary#left-campaign): their requests still
need a decision.

Times are in your computer's time zone.

## Decide a request {#decide}

1. Leave **Stage** on **To review** to see the requests nobody has decided.
2. Choose a button in the request's row: **Accept**, **Ignore** to decline
   it, or **Edit** to accept it for a different Ministry. Edit keeps the
   Family's choice beside yours.
3. In the window that opens, add a note if you like, and confirm.

Changed your mind? The request has left **To review**. After Ignore, set
**Stage** to **Ignored**. After Accept or Edit, set it to **To enter by hand**,
which a Ministry leader sees as Accepted. Choose **Apply filters**, then choose
the filled button again to send the request back to review.

If that button is greyed out, its tip says why: point at it, or hear it with a
screen reader. For example, Staff may already have marked the change entered
in ParishSoft.

Staff, Administrators and the Ministry's leaders can read a request's notes,
and see who wrote them. After an Edit, the new Ministry's leaders can read the
earlier notes too.

A Ministry leader can edit a request only into another Ministry they lead.

## Decide several at once {#several}

1. Tick the requests at the start of their rows.
2. Choose **Accept**, **Ignore** or **Back to review** above the table.

Ticks cover the page you are on. A button waits until every ticked request
offers it.

## Reach a Member {#contact}

Each Member's email and phone numbers are under the Member's name. “Not
published” means the Member has not agreed to share it.

While a request is still to review, you can note a call or an email you made.
Choose the Ministry in the row to open the
[request's own page](help:ministry-requests#request).

## Download the requests {#download}

Choose an export button below the table. The file holds the requests your
filters show, every page of them. While they show none, the buttons are
unavailable and say “Nothing to export yet.” The file has Members' contact
details and the notes on each request's own page, so keep it private.

“Submitted” says when each request came in. For one that the parish added, it is
the time of the Family's latest answers, not of its call.

## Enter accepted changes in ParishSoft {#enter roles=administrator,staff}

1. Set **Stage** to **To enter by hand**, and choose **Apply filters**.
2. Make each change in ParishSoft. Date a join on the first day of the
   [commitment period](help:glossary#commitment-period), and a leave on the
   day before it. The XLSX and both PDFs give the period's first and last day.
   A campaign that doesn't ask for pledges has no such period: date both on the
   day you enter them.

   In a downloaded file, go by “Ministry to enter”: after an Edit, “Ministry” is
   still the one the Family chose. Where it is blank, there is nothing to type,
   and “Stage” says why.
3. Choose **Entered** on its row. It takes no note.

If your memberships end each year, give a join the new end date, the one you use
for renewals. With the old one it becomes Confirmed, then ends with the others.

To find those joins, set **Stage** to **Confirmed**: a row says when the membership
ends in ParishSoft, and whether that is before the commitment period does. Look
before the old date passes: ParishSoft stops sending a membership that has ended,
so the row then says nothing.

A join needs a role that [counts as active](help:campaign-settings#active-roles),
so change the role of a Member whom ParishSoft already lists with one that
doesn't. A leave is done once the Member has no such role there.

Refreshes check the roster as of the commitment period's first day. Once the
period is under way, or without one, they check it as of their own date. Then
date a join or a leave on or before the day you enter it: a later date isn't
confirmed until that day.

If a [ParishSoft refresh](help:glossary#parishsoft-refresh) already shows a
requested change, the request keeps its stage, and its row says ParishSoft
already holds this value. A New Member's row doesn't say so. The request becomes
Confirmed only once it is accepted and marked Entered by hand.

A refresh finds a New Member by their ParishSoft Member DUID. Type it when you
[mark the New Member](help:census-changes#enter) in Census changes, or add it
there later.

Without the DUID, a refresh checks the person's requests only if it could tell
which new Member of the Family this is. Otherwise they stay at Entered by hand,
even if an entry was missed.

The row says who marked it and when, at Confirmed too.

To undo the mark, set **Stage** to **Entered by hand** (or **Confirmed**) and
choose **Apply filters**. Then choose the row's filled **Entered**, or a
Confirmed request's filled **Accept**, and say why.

The request goes back to To enter by hand with its decision. Nothing changes in
ParishSoft.

The Ministry's leaders can't read the note on this undo.

A Ministry a Family keeps makes no request. If your parish renews
memberships each year, renew those from
[Memberships to renew](page:memberships_to_renew).

## Type from a printed list {#typing roles=administrator,staff}

**Export list for typing (PDF)**, below the table, is a short list for somebody
who types from paper. It goes Ministry by Ministry, then by Member, with a box to
tick on each line. It has no contact details and no notes.

The top of each page gives the first and last day of the commitment period, if your
campaign has one: [which date to type](help:ministry-requests#enter).

1. Set **Stage** to **To enter by hand**. Choose a **Ministry** too if several
   people share the work. Then choose **Apply filters**. Requests to type again
   are not at that stage: choose **Not seen in ParishSoft** for those, or
   **Every stage** for both.
2. Choose **Export list for typing (PDF)**, and print it.
3. When a line is typed, tick it on paper. Then choose **Entered** on its row here:
   [who does what](help:review-lists#paper).

The list holds only requests that are still to be typed. If your filters show
others, its head says how many aren't listed. If they show none to type, the button is
greyed and a line says why.

Look in ParishSoft first where a line says “Typed before. Not seen in ParishSoft.”:
[the entry may be there](help:ministry-requests#not-seen). Ask before you type a line
that says the Family took its choice back, or that the Ministry was removed from the
campaign.

A New Member's line says how far the person is in
[Census changes](help:census-changes#enter). Add the person to ParishSoft only once
the change is accepted there. Look for the person in ParishSoft first if the line has
no DUID: somebody may have added them. Then write the DUID on the list, and type it
in Census changes too.

## A request stays at Not seen in ParishSoft {#not-seen roles=administrator,staff}

Before you type the change again, look at the membership in ParishSoft: its start
date, its end date, and whether its role
[counts as active](help:campaign-settings#active-roles). A membership with neither
date doesn't count: give a join its start date.

A join that starts after the commitment period begins is confirmed by itself, by
the first refresh once that day has come. So is a leave whose membership ends on
a later day.

A leave also stays here if the Member is in the Ministry twice in ParishSoft, for
example with two roles, and only one was ended. End both, on the date given for
a leave [above](help:ministry-requests#enter), or delete the extra one and end
the other.

If your memberships end on one day of the year, clear up the leaves here before
that day. Once a membership has ended, its leave becomes Confirmed by itself, even if
the end date was typed for the wrong person, such as the wife instead of the
husband. This list then no longer shows the mistake.

## Add a request {#add roles=administrator,staff}

Choose **Add**, above the table, for a request no Family sent, such as one made
by phone. It starts accepted, shown as Added by the parish, and the Family
must have responded.

## Stages, in short {#stages roles=administrator,staff}

Each choice of **Stage** shows how many requests are at it.

- **To review**: nobody has decided it yet.
- **To enter by hand**: accepted; waiting for Staff to change ParishSoft.
- **Entered by hand**: Staff marked it entered in ParishSoft.
- **Ignored**: declined; no change will be made. The outcome is under the
  stage.
- **Confirmed**: a [ParishSoft refresh](help:glossary#parishsoft-refresh) shows
  the change.
- **History**: replaced or withdrawn, by the Family or earlier by the parish;
  nothing to do. **Every stage** leaves these out. A request “Set aside: this New
  Member is Ignored” is here too, until someone undoes that Ignore in
  [Census changes](page:census_changes).

A request is also withdrawn when the Family's last submitted page did not
include it, for example a page opened before the request was made on another
device.

To enter by hand and Entered by hand also list requests for Members no longer
in ParishSoft. These offer only **Entered**.

A Family can change its mind, so one Member can have two requests about the same
Ministry. Each waits until you decide it or the Family withdraws it. Ignore the
one you don't need.

After you enter a New Member, the Family's form lists the person as a Member,
without requests not yet in ParishSoft. The Family may ask again. **Accept** the
row with a Member DUID. Unless the New Member row is already Entered by hand or
Confirmed, **Ignore** it (if it was accepted, choose its filled **Accept** first).

## The list and By Ministry {#list roles=administrator,staff}

The list can count more than a report page;
[here is why](help:questions#counts).

**By Ministry**, above the list, counts the current requests of every Ministry
you may follow up, whatever the filters show. Join requests and Leave requests
count every stage; To review counts those still waiting. A count opens just
those requests in the list. It starts closed, and this browser remembers it
open.

A Ministry marked Not in ParishSoft is gone from the latest ParishSoft data.
One marked Removed from this campaign was taken out after Families answered;
it loses the mark if it is added back. Their requests are kept.

## Leaders {#leaders roles=administrator,staff}

**Leaders**, in By Ministry, says whether anyone besides Staff can work a
Ministry's requests:

- **No leader:** ParishSoft lists nobody in one of the campaign's Ministry
  leader roles for it, with a valid email address. Staff or an Administrator
  decides its requests. If your parish means it so, there is nothing to do.
- **No user yet:** it has leaders, but none is a user of this portal yet, so
  none can sign in. An Administrator can import them on [Users](page:users).
- **Not signed in yet:** no leader has signed in, or none can sign in now.

Otherwise it shows how many leaders have signed in at least once and still
can. It is read again each time the page or its table is shown.

It doesn't say whether a leader decides anything:
[look at To review each week](help:during-the-campaign#leaders).

## The table {#table roles=administrator,staff}

- Member DUID is ParishSoft's [DUID](help:glossary#duid) for the Member.
  New Member means the Family added them on the form, so ParishSoft did not
  have them then.
- Leave (cannot participate) marks a Member who said they cannot take part in
  any Ministries.
- Removed beside a Ministry means an Administrator took it out of this
  campaign after the request was made.
- A name too long for its column ends in an ellipsis. Point at it, tab to it
  or tap it to see it whole.

The list opens in order of the Member's name. Choose the Member or Ministry
heading to sort by it. The Submitted column says when each request came in.

## Members no longer in ParishSoft {#gone roles=administrator,staff}

Requests for a Member that ParishSoft no longer lists in that Family, or lists
as inactive or deceased, are left out of the list and its counts, except at To
enter by hand and Entered by hand: nobody can decide them. Nothing is deleted.
If ParishSoft lists the Member again, the request comes back as it was.

To see them, set **Members** to No longer in ParishSoft. An accepted one still
offers **Entered**; the others offer no actions.

## What the Family sees {#family roles=administrator,staff}

A Family that signs in again sees the values you accepted, edited or added,
and, for a change you ignored, ParishSoft's value where the form can show it,
otherwise the Family's own answer. Edit a Family's answer only to make it
consistent (for example “St.” for “Street”) or to make a correction the Family
asked for.

A Family asking again for a request already decided, on a form opened before
Families saw reviewed results, makes no second request. The row says Family
asked again, with the date.

A request you ignored stays Ignored when the Family submits a page opened
before you ignored it, with that choice left as it was: it does not come back
To review.

A Family sees a request the parish added as chosen. If it unticks an added
join, or chooses to continue instead of an added leave, the request keeps its
decision. Its row says Family unticked or Family chose to continue, with the
date, for you to decide.

A request already Entered by hand that the Family undid says the same:
[look for those](help:ministry-requests#taken-back).

If the Family took a New Member off altogether, a request of theirs already
Entered by hand says Family removed this New Member.

To send an added request back to To review, choose its filled **Accept**
again. To drop it, send it back to review first (undo its filled **Entered**
before its **Accept**, if it is marked), then choose **Ignore**, which you can
undo like any decision.

## A choice taken back after you entered it {#taken-back roles=administrator,staff}

A Family can change its mind after you entered its request in ParishSoft. The
row in this list says so, but Home and the menu don't count the request. Look now
and then, and before you finish the campaign:

1. Set **Stage** to **Entered by hand**, and choose **Apply filters**. Look on
   every page of the list, under the stage, for Family unticked, Family chose to
   continue or Family removed this New Member. Then do the same with
   **Confirmed**.
2. If you aren't sure what the Family wants, ask. It may have changed its answer
   again after the date shown.
3. If it wants what you entered, leave ParishSoft as it is. A join needs nothing
   more. Send a leave back to To review as in step 5, but then **Accept** it and
   mark it **Entered** again.
4. Otherwise correct ParishSoft, if nobody has yet: take the Member out of the
   Ministry again, or put back one who stays after all.
5. Choose the row's filled **Entered** and say why, then its filled
   **Accept**, then **Ignore**. On a Confirmed leave, choose the filled **Accept**
   twice, then **Ignore**. A Confirmed join can stay as it is, and keeps these
   words.

## Stages for Ministry leaders {#leader-stages roles=ministry_leader}

- **To review**: nobody has decided it yet.
- **Accepted**: you or Staff accepted it. Staff change ParishSoft.
- **Ignored**: declined; no change will be made.
- **Confirmed**: a [ParishSoft refresh](help:glossary#parishsoft-refresh) shows
  the change.
- **History**: replaced or withdrawn; nothing to do. “Set aside” means Staff
  ignored the New Member who asked. If they undo that, the request comes back.

## If something looks out of date {#out-of-date roles=administrator,staff}

> **Ask IT:** If the names or Ministries look out of date, ask your IT person
> to check the ParishSoft connection. They can follow
> [Connect ParishSoft](help:connect-parishsoft#check).

## If something looks wrong {#leader-wrong roles=ministry_leader}

If a name or a Ministry looks wrong or out of date, ask the parish office or a
Staff person.

## In Testing mode {#testing}

While the site is in [Testing mode](help:glossary#testing-mode) and the
campaign has a Testing rehearsal, the list and each request's page show that
rehearsal's requests, and a notice says so. Decide them as you would live
ones, to practise. Going live deletes the Testing requests and every decision
made on them.

You can download them: the file's name and the file say Testing.

On Testing requests and in their file, a Ministry leader sees only the
contact details the Member has published in ParishSoft.

## A request's own page {#request}

Each request has its own page: one Family's request to join or leave a
Ministry, its Member's contact details and its follow-up history. Open it
from the Ministry in the request's row. Nothing on it changes the Family's
answers or the parish roster.

While the request is still to review, record what you did there:

1. Set **Contact status**. Done needs an **Outcome**.
2. To record a contact attempt, choose **How** you tried to reach the
   Member, then enter the **Date** and **Time**, and what happened if you
   like.
3. Choose **Save follow-up**, or **Save and next** to open the next request to
   review.

If somebody changed the request after you opened it, nothing is saved. The
page then shows the notes you typed. Copy what you need, reload the request with
the link there, and see what they did before you save again. If they decided the
request, its page has no form until the decision is undone on the list.

Each save is listed in the follow-up history. Decisions (Accept, Edit and
Ignore, each undone by choosing it again) are made on the list, and each is
listed in the history too, with its note. A request moved to another Ministry
and back keeps its notes and history, with the names of who wrote them.

A [ParishSoft refresh](help:glossary#parishsoft-refresh) never decides a
request. If ParishSoft already shows the change, the request stays at To review
and its row in the list says so, except for a New Member. Decide it all the same.

## Contact details {#contact-details}

The details come from ParishSoft: email and phones, and for a join request,
the Family's address, the Member's gender and age. For a leave request, they
show the Member's current role in the Ministry.

A Ministry's leaders see the email and phones of each Member who asked to
join or leave it, because asking is consent to be contacted about it.

Leaders see only what the Member allows to be shared in ParishSoft, with Not
published for the rest, once a request is withdrawn, for a Member who cannot
take part in any Ministries, and on Testing requests.

## Related {#related}

- [Review one at a time](page:review_wizard) does the same work, one at a time.
- [During the campaign: do the review work](help:during-the-campaign#review)
- [For Ministry leaders](help:for-ministry-leaders)
