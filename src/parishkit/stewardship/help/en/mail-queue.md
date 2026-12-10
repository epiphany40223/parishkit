---
title: Mail queue
audience: staff
summary: See every email waiting to go out, and follow a send to the Families as it goes.
pages: [mail_queue]
roles: [administrator]
phase: during
---

This page shows every email waiting to go out, of every kind, and updates by
itself. Once an email is sent, [Sent mail](page:deliveries) keeps its record.
The counts are for Testing until Production is activated, then Production. A
line under them says when the other mode also has emails waiting.

## Read the counts {#counts}

- **Queued**: waiting for its turn.
- **Sending now**: being handed to the mail service.
- **Waiting to retry**: the mail service refused it for now. It is tried
  again by itself.
- **Paused**: held while [mail is paused](page:delivery_control).

An email marked Not sure it arrived isn't waiting: it is never tried again by
itself. If a note says some Family email is waiting on a sending limit, it
goes out by itself when the wait ends.

## Follow a send to the Families {#send}

The Family send panel follows the invitation or reminder being sent now. With
none, it sums up the last one. The total counts every Family the send will
email, once each, though emails are prepared a few Families at a time.

- **Sent**: the mail service accepted the email. That doesn't prove it
  reached the inbox.
- **Remaining**: not sent yet.
- **Review failed emails** and **Review emails that may not have arrived**
  open those emails on Sent mail.

Families held behind their invitation, Families that couldn't be emailed,
stopped or not-needed emails, and Families in the No-reminders WorkGroup
aren't in the total. A reminder waits for a Family whose invitation hasn't
reached it yet, and is skipped if its time passes first.

**Current rate** counts the emails finished in the last five minutes, so
**Estimated finish** is only an estimate.

## Stop a send {#stop}

**Stop this send** ends the send the panel shows, in Testing or Production,
for example one with the wrong content. It shows how many emails won't go out,
then asks you to confirm. Emails already being handed to the mail service
finish, and nothing is sent twice. If you then fix the email's text, the send
stays stopped.

**Send to the rest**, on the line below the panel, then sends the stopped
email, with its newest text, to the Families the stop skipped, as a new send.
It first shows how many Families get it and a sample. Families who already got
it aren't emailed again. While it can't be used yet, the line says why.
