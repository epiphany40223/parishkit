---
title: Using the review lists
audience: staff
group: phase
summary: Find, decide, undo and download many items at once.
pages: []
roles: [administrator, staff]
phase: during
covers:
  - src/parishkit/stewardship/web/review_worklist.py
  - src/parishkit/stewardship/accounts/templates/stewardship/components/review-worklist.html
  - src/parishkit/stewardship/accounts/templates/stewardship/components/review-worklist-actions.html
  - src/parishkit/stewardship/accounts/templates/stewardship/components/review-worklist-dialog.html
  - src/parishkit/stewardship/accounts/templates/stewardship/components/review-worklist-note.html
  - src/parishkit/stewardship/accounts/templates/stewardship/components/review-worklist-row-forms.html
  - src/parishkit/stewardship/accounts/templates/stewardship/components/review-worklist-row-posts.html
  - src/parishkit/stewardship/accounts/templates/stewardship/components/review-worklist-value.html
  - src/parishkit/stewardship/accounts/templates/stewardship/components/filter-actions.html
  - src/parishkit/stewardship/accounts/templates/stewardship/table-selection.html
specs:
  - docs/specs/stewardship/review-pipeline/spec.md#review-worklist
  - docs/specs/stewardship/review-pipeline/spec.md#undoing-a-terminal-stage
---

A review list shows many items in one table, with a decision on each row.

## Find what you want {#find}

Every review list works this way, such as
[Census changes](page:census_changes).

1. Choose a **Stage**. Each choice shows how many items it holds.
2. Set the other filters, if you need them.
3. Choose **Apply filters**. **Clear filters** brings back the usual list.

If a search finds nothing, try one name only, such as the surname, or only the part
after an apostrophe: Brien for O'Brien.

## Decide one item {#decide}

1. Choose a button in the row of the list, such as
   [Pledges](page:pledges_to_enter): **Accept**, **Edit** or **Ignore**.
   Additional information and Limitations have no Edit.
2. Add a note if you like. Choose **Record**, or **Save** after an edit.

On Ministry requests, the Ministry's leaders can read your note.

## Decide several at once {#several}

1. Tick the rows on a list, such as [Pledges](page:pledges_to_enter).
2. Choose **Accept**, **Ignore** or another button above the table.
3. Choose **Record**.

The box in the table's heading ticks every row on the page that can be
decided. The window that opens says how many items it records, and one note
can cover them all.

Before you mark rows you typed from a
[downloaded list](help:review-lists#download), compare the number ticked, all
pages together, with the rows in the file: someone may have accepted more
since. Or let one person at a time enter a list.

Ticks cover the page you are on. To tick rows, show 100 per page or fewer. A
button waits until every ticked row offers it. If someone else changed one
first, nothing is recorded.

## Undo {#undo}

After a decision, the row leaves the Stage you were on, unless that is Every
stage. After Accept or Edit, the line above the list says where it is now. So
find it first:

1. On the list, such as [Pledges](page:pledges_to_enter), set **Stage** to where
   the row went, and choose **Apply filters**.
   - After Ignore: Ignored.
   - After Accept or Edit: To enter by hand, or Ready to update for a change the
     site sends to ParishSoft (Updated in ParishSoft once sent). On Additional information and Limitations: To
     handle.
   - After Entered by hand or Handled: the Stage of the same name. Once a
     refresh has checked an entered row, it may be at Confirmed or Entered
     incorrectly.
2. Choose the filled button in the row again, such as Accept or Ignore. If two
   are filled, choose the mark: Entered (for Entered by hand) or Handled.
3. Choose **Record**. The item goes back one step. For an Edit on Census
   changes, see [what happens to your value](help:census-changes#decide).

To undo several at once, tick them there and choose **Back to review** above the
table. To find your own, look at the rows: each row names who decided it last, and
when.

Undoing never changes ParishSoft: correct it there yourself. Undoing a step
after the decision, such as a mark, needs a note that says why.

A change being sent to ParishSoft can't be undone while the update runs. A
greyed button says why it can't be chosen: point at it, or hear it with a
screen reader.

## Read a row {#row}

- Each name has its [DUID](help:glossary#duid) on the line under it. A
  Member the Family added on its form shows
  [New Member](help:glossary#new-member) there instead. A Family's own
  answer, or a change to the whole Family, has no Member DUID.
- A Family [no longer in this campaign](help:glossary#left-campaign) has that
  mark after its name. Its answers still need a decision.
- Submitted and last decision shows when the Family sent it, then the
  [last decision](help:glossary#last-decision): who made it, when, and the
  note they left.

## When someone else is working too {#others}

A row that someone else changes updates by itself, usually within a minute.
It then says “Changed by someone else”. If you decide it before that, nothing
is recorded, and a line above the rows says so.

If the row is still listed, look at it again, then decide. If it has left the
list, find it at
[its new Stage](help:review-lists#undo), or on the Family's
[Timeline](help:timeline), which says who did what.

“Already marked Entered” means that somebody marked the row before you. Look in
ParishSoft: if the entry is there twice, remove one. A request to leave a
Ministry, or a changed detail such as an address, needs nothing: typing it twice
makes no second one.

A note or a value you had typed for that decision is not kept: type it again.

If you ticked several rows and one was changed, none of them is recorded. The
others stay ticked, so choose the button again for them. The changed row may be
at another Stage now. If the button is greyed, untick the row that the line
names.

On Pledges, a Family's new answer shows only when you reload the page. Reload it
before you start typing into ParishSoft. “The Family has answered again” means
that the pledge changed after you opened the page. If you typed the earlier
amount, correct it in ParishSoft.

## Download the list {#download}

Choose an export button below the table. The file holds the items your
filters show, in the order of the list. While they show none, the buttons are
unavailable and say “Nothing to export yet.”
[Additional information](help:additional-information#download) has one
difference. The [list for typing](help:ministry-requests#typing) holds only the
requests still to be typed.

Opening a list and each download are
[recorded](help:questions#recorded).

## Work from a downloaded list {#paper}

A file, or a printed list, stays as it was when you downloaded it. It doesn't
show what somebody decided, undid or typed since.

1. Download a new list each day, with only what is still to type. On
   [Ministry requests](page:ministry_report), set **Stage** to **To enter by
   hand** first. A PDF and a printed spreadsheet say on each page when they were
   made. Each page of a PDF also says which Stage it lists.
2. Give each person a part of their own:
   - Best is one person for each list.
   - On Ministry requests, each takes their own Ministries.
   - On Census changes, each takes their own kinds of change.
   - On Pledges, sort by Family, and agree on the letter where the second person
     starts.
3. If you are a user of this site, look each line up there before you type it. If it
   isn't at **To enter by hand** any more, somebody changed it: ask before you type.
4. Type it into ParishSoft, and choose **Entered** on its row the same
   day.
5. Destroy the printed list when the day's work is done. It holds personal
   details.

Someone who isn't a user can type from a list made the same day:

1. They tick each line on paper as they type it. Beside a line that they couldn't
   enter, they write why. Beside a New Member, they write the person's new Member DUID.
2. The same day, a user finds those lines on the site, ticks them there, and
   chooses **Entered by hand**.
3. The user marks New Members [one by one](help:census-changes#enter), each with
   its DUID.

For Ministry requests, give a volunteer the
[list for typing](help:ministry-requests#typing). The other files hold more than
typing needs, such as notes, addresses and phone numbers.

[Memberships to renew](page:memberships_to_renew) has no such mark: the next
refresh shows what was renewed. Its XLSX and PDF files, and those of
[Census changes](page:census_changes), say “ParishSoft data as of”. What was
typed after that time isn't in them.
