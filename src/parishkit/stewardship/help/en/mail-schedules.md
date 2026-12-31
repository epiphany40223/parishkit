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
show a review, and nothing changes until you choose Apply (or Apply and
send) and it says Applied. You then return to the list, or to the calendar if
you came from it.

A send time that has already passed is allowed: it is the way to send a missed
email now. The review then says when the email goes out, and if that is at
once, its button is Apply and send.

While the campaign is sending, that is right after you apply the change, to
every Family still owed it, and it cannot be recalled.

A reminder doesn't go to a Family that a later reminder has reached, or may
have. To send it to them too, give it a time that is still ahead.

If you typed the email's text here and a message says that it or other settings
changed, copy your text before you reload the page. A user or Ministry leader added
meanwhile doesn't matter.

If the email has a [plain-text version](help:pages-and-emails#write) written by
hand, changes to its text don't reach it. The message after you save says so.

While you set up the campaign in Testing, New and Edit save without a review,
and you always return to the list; the email then goes only to the Testing
recipient.

**Delete selected** asks first, then cancels the sends that have not started.
Email already sent is never recalled.

During campaign setup, this step is to do again once no invitation is scheduled,
even if report emails are. Schedule one, or choose
**Continue without schedules for now**. Going live needs exactly one.

## Add last year's schedules {#last-year}

If the campaign was created from
[last year's file](help:campaign-settings#from-file), this page suggests last year's
invitation, reminders and report emails during campaign setup, while no schedule is
saved. Each is as many days after the campaign's start as last year, at the same time
of day in the campaign's time zone. Until you add them, they follow a changed start.

Check each date and untick the report emails you don't want. Then choose **Add these
schedules and continue**. Nothing is saved or sent before that.

What can't be suggested, such as a reminder after the campaign's end, is listed with the
reason. Add last year's suggestions first: once any schedule is saved, they are gone.
Then add yourself what you still need. **See what to check in last year's file** keeps
that list until the campaign goes live.

## Read the list {#list}

Status shows where each schedule is, such as Upcoming or Sent. After going
live, it can say "Preparing mail failed": then open
[Production activation](page:production_progress). Last send
counts the emails delivered and failed. An email that failed before it was sent
counts as failed, so it doesn't keep a schedule at Sending.

In [Testing mode](help:glossary#testing-mode), Sent means that test copies went
to the Testing recipient, and Last send counts them as test emails. Families
still get the invitation once you go live.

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
