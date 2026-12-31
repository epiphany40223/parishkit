---
title: Mail queue
audience: staff
group: page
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

An email marked Not sure it arrived or Failed isn't waiting: it is never
tried again by itself. Nor is an invitation or reminder that wasn't sent before
the campaign closed: it won't go out, and only counts here while a pause holds
it.

A note says when Family email is held up. A sending limit or a pause after a
mail outage ends by itself, but somebody should look into an outage that lasts
an hour. A halted mail sender, marked Warning, needs a person. If many emails are
refused for now, [look into it](help:sent-mail#waiting) before their tries run
out.

[When something goes wrong](help:when-something-goes-wrong#stopped) says what to
do for the usual reasons that no emails go out, and when to call your IT person.

## Follow a send to the Families {#send}

The Family send panel follows the invitation or reminder being sent now. With
none, it sums up the last one, or an earlier one that still has emails that
failed before they were sent.

A send is in progress while it has emails left to prepare or send. If its
schedule is moved or edited, its emails from then on are a new send.

The total counts every Family the send will email, once each, though emails
are prepared a few Families at a time. While the Family list is being
refreshed, the total shows once it is known.

- **Sent**: the mail service accepted the email. That doesn't prove it
  reached the inbox.
- **Remaining**: not sent yet. The part not prepared yet is in brackets.
- **Review failed emails** and **Review emails that may not have arrived**
  open those emails on Sent mail.
- **Review emails that failed before they were sent** opens them there too, to
  [try many again at once](help:sent-mail#bulk).
- **Review emails that failed before they were prepared** opens them on
  [Background work](page:background).

Families held behind an earlier email, Families that couldn't be emailed,
stopped or not-needed emails, and Families in the No-reminders WorkGroup
aren't in the total. [How campaign mail
works](help:how-campaign-mail-works#none) says what each of these means.

A reminder waits for a Family whose invitation hasn't reached it yet, and is
skipped if its time passes first. It also waits while the Family's earlier
reminder failed before it was sent, or may not have arrived, until that one is
tried again, settled or stopped.

While no new emails are being prepared, for example while a campaign change
is applied, the panel says the send is held instead of sending.

If you go live after the campaign's start, the mail already due is prepared
first, and the panel says so. If it says that preparing failed, choose
**Retry** on [Production activation](page:production_progress): no invitation,
reminder or report email goes out until that works. An
alert tells Administrators too.

**Current rate** counts the emails finished in the last five minutes, so
**Estimated finish** is only an estimate.

## Stop a send {#stop}

**Stop this send** ends the send the panel shows, in Testing or Production,
for example one with the wrong content. It shows how many emails won't go out,
then asks you to confirm. Emails already being handed to the mail service
finish, and nothing is sent twice. If you then fix the email's text, the send
stays stopped.

An address the mail service [refused for now](help:sent-mail#one) isn't tried
again after a stop. If such tries are all that is left of a send, the panel says
so, and you can stop them too. The stop counts them. Once the campaign has
closed, no address is tried again, and the panel says that instead.

You can also stop a send that is over but has emails that failed before they
were prepared or sent. If many couldn't be prepared, that is quicker than
retrying each one: fix the cause, stop the send, then choose **Send to the
rest**.

If they were prepared but failed before they were sent, don't stop the send:
[try them all again](help:sent-mail#bulk) on Sent mail.

If the cause was the email's own text, don't stop the send: once you apply [the
corrected text](help:pages-and-emails#edit), it goes to those Families by
itself.

Until you choose **Send to the rest**, a stopped invitation isn't sent to
Families who join later either.

In Production, Home says that a send was stopped for as long as Families are left
without it. In Testing it doesn't.

If you go live after the campaign's start, you can't stop a send until the mail
already due is prepared. None of it goes out before then; [pause
mail](page:delivery_control) to keep it held afterwards.

**Send to the rest**, on the line below the panel, then sends the stopped
email, with its newest text, to the Families the stop skipped: it moves the
email's send time to now, so it goes out as a new send. It first shows how
many Families get it and a sample. Families who already got it aren't emailed
again.

A stopped reminder doesn't go to a Family that a later reminder has reached, or
may have.

While it can't be used yet, the line says why. If another settings change still
waits, the preview says so: keep the send stopped until [that change is
finished](help:change-status#earlier). With several sends stopped, one
that can go now comes first.

## Related {#related}

- [During the campaign: watch the mail go out](help:during-the-campaign#mail)
- [How campaign mail works](help:how-campaign-mail-works)
- [Does watching a page keep me signed in?](help:questions#signed-in)
