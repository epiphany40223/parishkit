---
title: Ministry requests
audience: staff
summary: Decide the requests Families made to join or leave a Ministry.
pages: [ministry_report, ministry_followup_item]
roles: [administrator, staff, ministry_leader]
phase: during
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/ministry-worklist-add.html
  - src/parishkit/stewardship/accounts/templates/stewardship/ministry-worklist-edit.html
  - src/parishkit/stewardship/accounts/templates/stewardship/ministry-worklist-export.html
  - src/parishkit/stewardship/accounts/templates/stewardship/ministry-worklist-filters.html
  - src/parishkit/stewardship/accounts/templates/stewardship/components/testing-export-reason.html
---

When a Family asks to join or leave a Ministry, the request waits here until
someone decides it. Deciding does not change ParishSoft. Staff enter accepted
changes there afterwards. Ministry leaders know this page as Review in bulk.

## Decide a request {#decide}

1. Leave **Stage** on **To review** to see the requests nobody has decided.
2. Choose a button in the request's row: **Accept**, **Ignore** to decline
   it, or **Edit** to accept it for a different Ministry.
3. In the window that opens, add a note if you like, and confirm.

Changed your mind? Choose the filled button again to send the request back
to review. If it is greyed out, its tip says why: point at it, or hear it with a
screen reader. For example, Staff may already have marked the change entered
in ParishSoft.

A Ministry leader can edit a request only into another Ministry they lead.

## Decide several at once {#several}

1. Tick the requests at the start of their rows.
2. Choose **Accept**, **Ignore** or **Back to review** above the table.

Ticks cover the page you are on. A button waits until every ticked request
offers it.

## Reach a Member {#leader-contact roles=ministry_leader}

Each Member's email and phone numbers are under the Member's name. “Not
published” means the Member has not agreed to share it.

While a request is still to review, you can note a call or an email you made.
Choose the Ministry in the row to open the request's own page.

## Download the requests {#leader-download roles=ministry_leader}

Choose an export button below the table. The file holds the requests your
filters show. It has Members' contact details, so keep it private.

## Enter accepted changes in ParishSoft {#enter roles=administrator,staff}

1. Set **Stage** to **To enter by hand**, and choose **Apply filters**.
2. Make each change in ParishSoft. Date a join on the first day of the
   [commitment period](help:glossary#commitment-period), and a leave on the
   day before it.
3. Choose **Entered by hand** on its row.

## Add a request {#add roles=administrator,staff}

Choose **Add**, above the table, for a request no Family sent, such as one made
by phone. It starts accepted, and the Family must have responded.

## Stages, in short {#stages roles=administrator,staff}

- **To review**: nobody has decided it yet.
- **To enter by hand**: accepted; waiting for Staff to change ParishSoft.
- **Entered by hand**: Staff marked it entered in ParishSoft.
- **Ignored**: declined; no change will be made.
- **Confirmed**: a [ParishSoft refresh](help:glossary#parishsoft-refresh) shows
  the change.
- **History**: replaced or withdrawn; nothing to do.

## Stages for Ministry leaders {#leader-stages roles=ministry_leader}

- **To review**: nobody has decided it yet.
- **Accepted**: you or Staff accepted it. Staff change ParishSoft.
- **Ignored**: declined; no change will be made.
- **Confirmed**: a [ParishSoft refresh](help:glossary#parishsoft-refresh) shows
  the change.
- **History**: replaced or withdrawn; nothing to do.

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
rehearsal's requests, and a notice says so. Going live deletes them. You
can't decide, record or download Testing requests yet, so their rows have no
action buttons and a request's form is greyed out.

On Testing requests, a Ministry leader sees only the contact details the
Member has published in ParishSoft.

## Related {#related}

- [Review one at a time](page:review_wizard) does the same work, one at a time.
- [For Ministry leaders](help:for-ministry-leaders)
