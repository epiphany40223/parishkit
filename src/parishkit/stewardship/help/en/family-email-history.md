---
title: Family email history
audience: staff
group: page
summary: See each invitation and reminder sent to Families, and how it turned out.
pages: [family_email_sends]
roles: [administrator]
phase: during
---

Each row is one send of the invitation or a reminder, in Testing or
Production, newest first. If its schedule changes, the new time is a new row,
and the earlier row keeps what it sent and shows the unsent emails the change
cancelled.

Each Family counts once, by its latest email for that send, as in the Family
send panel on [Mail queue](page:mail_queue).

Select a count to see those emails on [Sent mail](page:deliveries).

## Read a row {#row}

- **Scheduled**: when the send was due. A send is listed once its first email
  is planned.
- **First email** and **Latest result**: when the first email was prepared,
  and when the last one got its result. A Production reminder is prepared up
  to two hours ahead, so its first email can be before Scheduled. Sending a
  failed email again, or a late reminder to a Family that is back, moves the
  latest result and the duration.
- **Total**: the emails Sent, Failed or Not sure it arrived, and any
  still to send. The counts under **Not in the total**, such as Families that
  already responded or are in the No-reminders WorkGroup, aren't part of it.
- **Sent**: includes Families that left the campaign since. So for the
  invitation it can be higher than Invited on
  [Response dashboard](page:response_dashboard), which at first counts only the
  Families in the campaign today.

[How campaign mail works](help:how-campaign-mail-works) says what Sent,
Failed, Not sure it arrived, Cancelled, Not needed, Couldn't be emailed and
Held mean. An email that failed before it was prepared has no email to list:
find it on [Background work](page:background). If there are many, see
[Stop a send](help:mail-queue#stop).

## A stopped send {#stopped}

A send that an Administrator stopped says **Stopped** and when. **Stopped**
under Not in the total counts the Families it skipped, including those whose
emails weren't prepared yet. While the skipped Families can still be emailed,
the row links to [Send to the rest](help:mail-queue#stop) on Mail queue.

## Reminder numbers and live sends {#numbers}

Reminders are numbered by their current scheduled time, in either mode, so
Reminder 1 is the earliest on
[Dates and mail schedules](page:schedule_settings). A removed reminder has no
number. Choose **In progress: watch it live** to follow a send on Mail queue.
This page doesn't update by itself.

## Related {#related}

- [During the campaign: watch the mail go out](help:during-the-campaign#mail)
- [How campaign mail works](help:how-campaign-mail-works)
- [Does watching a page keep me signed in?](help:questions#signed-in)
