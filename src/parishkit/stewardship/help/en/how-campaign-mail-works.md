---
title: How campaign mail works
audience: staff
group: intro
summary: What the campaign emails, how a send reaches the Families, and what each email's result means.
pages: []
roles: [administrator, staff]
phase: any
---

The campaign emails each Family in it that can get email: the invitation,
then the reminders, and a receipt when the Family submits. Report emails go to
Administrators, Staff and others, and notices about the system to
Administrators. [How mail reaches a Family](help:families-and-codes#reach)
says which Families get email, and which get a letter instead.

## In Testing mode {#testing}

While the site is in [Testing mode](help:glossary#testing-mode), every
campaign email goes to the
[Testing recipient](help:glossary#testing-recipient), never to a Family.
[Sent mail](page:deliveries) shows Testing and Production email apart and
starts with the mode the site is in, and [Mail queue](page:mail_queue) counts
that mode's email. [Family email history](page:family_email_sends) lists the
sends of both, each marked with its mode.

## From the schedule to the inbox {#send}

[Dates and mail schedules](page:schedule_settings) sets when the invitation
and each reminder go out. A send's emails are prepared a few Families at a
time, wait their turn, and are handed to the mail service. Mail queue follows
a send as it goes, and Family email history keeps each send's results.

The invitation's emails are prepared at its time. In Production a reminder's
are prepared up to two hours before its time, but none goes out before it: a
Family that responds meanwhile isn't sent it, and text edited meanwhile goes
out as edited.

Each email goes to all of a Family's addresses at once. The mail service can
take it for some addresses and refuse others.

## What an email's result means {#results}

- [Delivered](help:glossary#delivered), called Sent on Mail queue and Family
  email history.
- [Not sure it arrived](help:glossary#not-sure).
- Failed: the email could not be sent.
- Still sending: on its way: queued, being handed to the mail service, or
  waiting to retry. Nothing is needed unless its line on Sent mail says
  Warning.
- Not sent (cancelled): cancelled before it was sent. Family email history
  counts it as Cancelled (below).

```flow When an email fails or may not have arrived
The mail service didn't accept the email, or didn't confirm that it did.
- Not accepted: it is tried again by itself while that can help. After that it shows as Failed.
- Not confirmed: it shows as Not sure it arrived, and is never tried again by itself.
Settle it: an Administrator opens the email on [Sent mail](help:sent-mail#one) and answers its question, if it asks one.
Settled: the answer sends the email again, or records it as Delivered or Failed.
```

The email's page on Sent mail says whether it can be sent again.

## Why a Family gets no email from a send {#none}

- Not needed: the Family already responded, a later email replaced this one, a
  later reminder reached it first, the schedule changed, or the campaign closed.
- Couldn't be emailed: the mail service refused the Family's addresses for
  good, or the Family lost its address or left the campaign after its email was
  planned. Once it can be emailed again, its invitation goes out by itself, or
  the reminder it missed does, unless a later one takes its place.
- Held: a reminder waits while the Family's invitation hasn't reached it:
  not sent yet, failed, not sure it arrived, or stopped. If the reminder's
  time passes first, it is skipped for that Family. It also waits for an
  earlier reminder that failed before it was sent, or is not sure it arrived.
- Cancelled: prepared, then cancelled before it went, for example because the
  schedule changed or the Family responded. The Family also counts as Not
  needed, Couldn't be emailed or Stopped.
- Stopped: an Administrator stopped the send before the Family's email went.

A Family that has no email address the campaign can use is usually in none of
these counts. Only if you went live after a send's time does Couldn't be emailed
count it for that send. So 0 at Couldn't be emailed doesn't mean that every
Family has an address.

To list the Families that email can't reach, open
[Campaign Family directory](page:family_directory), set **Campaign mail can
reach** to By postal mail only and choose **Apply filters**. Then do the same
with Neither email nor postal mail.

Families in the [No-reminders WorkGroup](page:reminder_workgroup) get no
reminders. An address the mail service refuses for good gets no more campaign
email for that Family until it is cleared on
[Refused addresses](page:delivery_refusals).

## When something goes wrong {#problems roles=administrator}

- To hold all the campaign's email while you fix something,
  [pause mail](help:pause-and-resume-mail).
- To end one send, for example one with the wrong text,
  [stop it](help:mail-queue#stop) on Mail queue.
- After a mail outage, or if many emails failed before they were sent, settle
  them at once on [Sent mail](help:sent-mail#bulk).
- After a restore, decide the [held emails](help:held-emails), so no Family
  gets the same email twice.

## Related {#related}

- [During the campaign](help:during-the-campaign)
- [Families and codes](help:families-and-codes)
- [Questions](help:questions)
