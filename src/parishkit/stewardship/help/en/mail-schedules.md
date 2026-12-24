---
title: Dates and mail schedules
audience: staff
group: page
summary: Plan when the invitation and each reminder go out.
pages: [schedule_settings, schedule_new, schedule_edit, schedule_delete]
roles: [administrator]
phase: before
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/repeat-dates-preview.html
---

Each schedule sends one saved email on a date within the campaign dates,
which each schedule page shows. Times are in your computer's time zone.

- **Initial invitation (required):** the first email to every Family, with its
  link and Family code. Going live needs exactly one.
- **Reminder (optional):** to Families who have not responded. Add as many as
  you like, each after the invitation, at its own date and time. Families in
  the [No-reminders WorkGroup](page:reminder_workgroup) get none.

Submission receipts and alerts go out by themselves when they are needed, so
they need no schedule.

New campaign dates can also open this page, to review them together with
the schedules: see [Change the campaign dates](help:mail-schedules#dates).

## Add or change a schedule {#change}

Choose **New scheduled email**, then the mail type, date, time and email. A
reminder can also repeat. Edit changes a schedule that has not run yet. Both
show a review, and nothing changes until you choose Apply and it says
Applied. You then return to the list, or to the calendar if you came from
it.

A send time that has already passed is allowed: it is the way to send a missed
email now. The review then says when the email goes out. While the campaign is
sending, that is right after you apply the change, to every Family still owed
it, and it cannot be recalled.

While you set up the campaign in Testing, New and Edit save without a review;
the email then goes only to the Testing recipient.

**Delete selected** asks first, then cancels the sends that have not started.
Email already sent is never recalled.

## Read the list {#list}

Status shows where each schedule is, such as Upcoming or Sent. Last send
counts the emails delivered and failed. An email that failed before it was sent
counts as failed, so it doesn't keep a schedule at Sending.

A draft links to **Change the dates in Campaign settings**, a live campaign
to **Change the end date in Campaign settings**. **Campaign calendar** shows
every send by date.

## Change the campaign dates {#dates}

For a draft campaign with saved schedules, new campaign dates chosen in
[Campaign settings](page:campaign_settings) open here, not saved yet, with
every schedule's editor.

For a live campaign, a new end date is reviewed and applied on Campaign
settings. It comes here only when a saved schedule would fall after it:
Campaign settings then refuses it, with a link to this page.

Change or delete each schedule that would fall outside the new dates, or add
one, then choose **Review changes**. The review shows what would change and
the sends it affects. Nothing changes until you choose Apply and it says
Applied.

New dates also move the report emails that follow them. If one then has send
times that passed without a send, the review says when its email goes out.

## Related {#related}

- [Before the campaign: plan the dates and mail](help:before-the-campaign#dates)
- [Campaign calendar](help:campaign-calendar)
- [How campaign mail works](help:how-campaign-mail-works)
