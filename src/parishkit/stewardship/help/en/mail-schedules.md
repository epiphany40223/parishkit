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

Each schedule sends one saved email on a date within the campaign dates.
Times are in your computer's time zone.

- **Initial invitation (required)**: the first email to every Family, with its
  link and Family code. Going live needs exactly one.
- **Reminder (optional)**: to Families who have not responded, after the
  invitation, each at its own date and time. Families in the
  [No-reminders WorkGroup](page:reminder_workgroup) get none.

Submission receipts and alerts need no schedule.

## Add or change a schedule {#change}

Choose **New scheduled email**, then the mail type, date, time and email. A
reminder can also repeat. Edit changes a schedule that has not run yet. Both
show a review, and nothing changes until you choose Apply.

**Delete selected** asks first, then cancels the sends that have not started.
Email already sent is never recalled.

## Read the list {#list}

Status shows where each schedule is, such as Upcoming or Sent. Last send
counts the emails delivered and failed.

A draft links to **Change the dates in Campaign settings**, a live campaign
to **Change the end date in Campaign settings**. **Campaign calendar** shows
every send by date.
