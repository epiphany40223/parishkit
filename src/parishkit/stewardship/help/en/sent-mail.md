---
title: Sent mail
audience: staff
group: page
summary: Find any email the system sent or is about to send, and settle one that failed or may not have arrived.
pages: [deliveries, delivery#one]
roles: [administrator]
phase: any
---

Each row is one email of any kind: Family invitations, reminders, receipts
and tests, report emails, notices to Administrators, and Ministry leader
emails. Choose an email's time under **When** to open its own page.

## Read a row {#row}

**When** is the time of the email's latest change, such as its delivery. Sort
by When to see the newest first.

**Recipient** is the Family the email is for, by its name in the latest
ParishSoft data, with its Family DUID in the next column. An email to a person,
such as an Administrator's report or a Ministry leader's sign-in email, shows
their Name on [Users](page:users), or their address.

## Find an email {#find}

- **Recipient**: part of a name, a Family DUID, an email address or a
  delivery ID.
- **Purpose** and **Delivery** narrow the list. Needs attention, under
  Delivery, lists the emails that failed or may not have arrived.
- **From** and **Through** are whole days in your computer's time zone.
- **Production** and **Testing** choose which emails show. The page starts
  with the current mode. Testing email goes only to the
  [Testing recipient](help:glossary#testing-recipient).

Then choose **Apply filters**. A Family's name on a Production email opens
its [Timeline](help:timeline), and a user's name opens theirs. Any other
recipient lists everything sent to them.

Needs attention holds Not sure it arrived, and Failed unless it was recorded as
not sent. A notice or Ministry leader email is in it only while Not sure it
arrived, since its page never sends it again. An archived campaign's emails
are left out: their pages offer nothing to do.

A Failed one stays there even when it can't be sent again; its page says why. If
its Family has answered, leave it.

If its page says that the Family can't be emailed now,
[correct its address](help:refused-addresses#correct), unless the Family left the
campaign: a new invitation then goes out by itself. The Failed one can't be sent again then: its page links the new one,
unless that was cancelled.

The old one leaves Needs attention once the new one is on its way, and comes back if
that is cancelled, recorded as not sent, or can't go out. If the new one fails, that one is
listed instead. The old one stays under Failed.

Not delivered lists the emails that finished without delivery (Failed and
Not sent), and Still sending those still on their way.

## Read the Delivery column {#delivery}

- Delivered: the mail service accepted the email. That doesn't prove it
  reached the inbox.
- Not sure it arrived: the mail service didn't confirm either way. It is
  never tried again by itself: open it to decide what to do.
- Failed: the email could not be sent. Its page says whether it can be sent
  again. "Before it was sent" means the mail service never took it and the
  automatic tries have ended: choose **Try again now** on its page, or [for
  many at once](help:sent-mail#bulk).
- Still sending: on its way. Nothing is needed unless its line says Warning.
  The words in brackets say where it is: queued, waiting to retry, or being
  handed to the mail service. An email that waits for something else often
  [says what](help:sent-mail#held).
- Not sent (cancelled): cancelled before it was sent. Its page says when the
  Family was missing from ParishSoft or had no working address, and what it
  gets next, that a later reminder came first, that a later alert about the
  same problem was sent instead, or why a report email was cancelled.

A mark such as "1 address refused" means the mail service refused one of the
Family's addresses for good, or that one was reported bounced. The email can
still show Delivered: usually another address took it.

The mark opens the Family's [refused addresses](page:delivery_refusals). The
Review refused addresses link under the heading counts the ones not yet
resolved. [How campaign mail works](help:how-campaign-mail-works#results) says more.

## When an email waits {#held}

A confirmation, invitation or reminder can stay Still sending because something
holds it. Its row and its page say what, and link where to act.

Once that is settled, the email goes out by itself, unless it is no longer
needed: for example, you decide after a restore that it was already sent, or
the campaign closes before an invitation or reminder goes out.

An invitation or reminder that the close left unsent says that it won't be sent.
It is cancelled by itself, usually within about 12 hours, so leave it alone.

A line marked Warning lasts until a person acts:

- Another email to the Family may not have arrived: open that email and
  settle it.
- The Family has no email address, or is no longer in this campaign:
  correct the Family in ParishSoft
  ([How mail reaches a Family](help:families-and-codes#reach)). The next refresh
  brings that in.
- Every address of the Family is set aside: correct the address in
  ParishSoft, or clear it on [Refused addresses](page:delivery_refusals).
- A decision after the restore: decide on
  [Held emails](page:held_emails).
- The Family links are not made (Testing only): run a full
  [refresh from ParishSoft](page:source_refresh).

Other lines, such as ParishSoft data being updated or another email to the Family
being sent, usually end by themselves within a minute or two. While
[mail is paused](page:delivery_control), every campaign email waits. After going
live, [Production activation](page:production_progress) shows whether the mail
already due is still being prepared.

A report email waits while a change to the report or to Users that takes its
recipient off the report, or deletes it, is still to be applied. Then it is
cancelled. The other recipients' emails go out as usual.

If it still waits after 20 minutes, ask your IT person why the change isn't applied.

If a Family calls about a missing confirmation, find the Family here and read the
line under Delivery. The Family's answers are saved whether or not the email has
gone out.

## Notes above the list {#waiting}

A note says when some Family email is waiting to be sent, and links
[System health](page:system_health):

- Marked Warning, the mail sender is halted: nothing goes out until the fault
  is fixed. System health says what to do.
- After a mail outage, sending is paused for a while, then tried again by
  itself.
- At a sending limit, the site's own or Gmail's, nothing needs doing: the
  emails go out by themselves when the wait ends.
- Emails waiting longer than usual to retry are ones the mail service
  refuses for now. It may want fewer emails, or a policy may be against the
  email. Each is tried again by itself, usually until about 17 hours after its
  first try, or after it was last sent again, and then shows as Failed.

If many emails wait to retry, [pause mail](page:delivery_control) before their
tries run out. Open one to see which addresses were refused, then check the
email's text and the sender's settings. If the mail service refuses the emails
to three Families in a row, sending halts by itself, and [System
health](page:system_health) says what to do.

Another note says a report email is waiting, when an earlier copy to one of
its recipients may already have been delivered. Open the earlier email it
links and settle it. The report then goes out by itself.

## Fix many emails at once {#bulk}

Tick the emails, then choose:

- **Send again** for ones that show Failed.
- **Try again now** for ones that show Failed (before it was sent). Fix the
  cause first.
- **Record as not sent** for Not sure it arrived ones that Google's email log
  shows weren't sent. Missing from the Sent folder isn't enough.

The codes and links Families already have keep working. Only the current
campaign's emails that one of these covers have a box. An email that was ever
Not sure it arrived can be tried again only on its own page, since it may have
arrived.

Select all N matching selects every such email the filters list, on every
page. They must all need the same action, so first choose one kind under
Delivery: "Failed (before it was sent)", "Failed (when it was sent)" or "Not
sure it arrived". "Failed" lists both kinds.

Send again and Try again now wait while a change to the campaign's emails, their
dates or the sender's settings is waiting to be applied, or the emails would go out
without it. The message names the change. If nothing holds the change and it
still isn't applied after 20 minutes, you are warned and can go on.

They leave out a report email if a waiting change to the report or to Users takes
its recipient off the report, or deletes it. The message says how many.

Each action shows how many emails it covers and asks for a note. Nothing
changes until you confirm it. Each email is then checked on its own. One that
changed since, or whose Family has answered or got a newer invitation, is skipped,
and the page says why.

Send a failed reminder again before the next reminder goes out. A Family that
the later one reached, or may have reached, doesn't get the older one any more,
even if you correct its text or choose [Send to the rest](help:mail-queue#stop).

If some are left, choose **Continue**.

## Settle one email {#one}

An email's page says at the top whether anything is left to do. A delivered
email needs nothing. A failed one, or one Not sure it arrived, usually asks a
question, such as **What did you find?** or **Send it again?**. Each answer
saves your note under **Admin evidence and decisions** and does one thing.

A failed email can't be sent again while a change to the campaign's emails is
waiting to be applied, such as a corrected text. Its page names the change. If
nothing holds the change and it still isn't applied after 20 minutes, the page
warns you and lets you send it.

Once that is applied, open the email's page again. If the change was to this
email's own text or date, Families still owed it get the new one by themselves. If
you can still choose Yes, send it again.

A report email can't be sent again while a waiting change to the report or to Users
takes its recipient off the report, or deletes it. The emails to recipients who stay
still can.

An email marked Not sure it arrived waits for no other change, and you can still
say whether it was sent. If you mark it as delivered, it counts as delivered and
can't be sent again. If you aren't certain, choose "I can't tell yet".

[One email goes to all of a Family's addresses at
once](help:how-campaign-mail-works#send), so each address shows what the
latest try recorded for it.

When the mail service takes an invitation or reminder but refuses an address
for now, the same email, with the same code and link, is tried again for that
address alone for about 17 hours, and the address says "refused for now,
trying again". In a delivered email, one that says only "refused for now"
isn't sent this email again.

The tries end early once the Family has answered or the send is stopped. A
reminder's also end once the Family is in the [No-reminders
WorkGroup](help:no-reminders-workgroup).

This is checked when the next try is due, up to 12 hours later. Until then the
address still says "trying again"; after that it says why it wasn't.

The campaign's close ends the tries too, and the address says so at once.

If no address took the email, it is tried again as a whole, and shows as
Failed when the tries run out. If you then send it again, it gets all its
tries again.

"Refused for now" can also mean the mail service has a policy against the
email. That doesn't set the address aside. A test email refused by a policy
shows as Failed at once.

## Report a bounce {#bounced}

A delivered Production Family email can still bounce: a "delivery failed" message
arrives at the **From address** set on
[Outgoing email addresses](page:integration_settings/email), not at the Reply-to
address. Don't forward it: it can hold the Family's code and link.

Read its reason first. Report an address only if the bounce says that it doesn't
exist or is closed. If the domain, the part after the @, wasn't found, the address
doesn't exist either.

If the message says that delivery is delayed or will be tried again, wait: the
email may still arrive. Report nothing unless a later message says that it failed.

Don't report a full mailbox: it may work again, and a reminder may arrive. Don't
report blocked, spam or policy either: that is about the sender or the text, and
reporting would set a good address aside. If several bounces say so, [pause mail](page:delivery_control)
and tell your IT person.

Report the address under **Did this email bounce?** on the email's page. It is
set aside for this Family, as a refused address is, and listed on
[Refused addresses](page:delivery_refusals).

Reporting sends nothing and doesn't change the Family's code or link. The
report shows in that panel at once, and in the page's Refused addresses line
the next time you open the page.

If every address bounced, nobody in the Family has the email, and it isn't
sent again, even once an address is corrected or cleared. When you next open
the page, its top says so, what comes next, and whether to give the Family
its code, for example by phone. Do that
[before you correct the address](help:refused-addresses#correct).

Report a bounce once for each Family, on any of its emails to that address. The
Family's other emails to it may not have arrived either, and their pages say so.

Two Families can share an address. To see whether another one has it, type the
address under **Recipient** at the top of [Sent mail](page:deliveries) and choose
**Apply filters**. Report it on an email of each Family, and correct it for each in
ParishSoft.

## Related {#related}

- [During the campaign: watch the mail go out](help:during-the-campaign#mail)
- [How campaign mail works](help:how-campaign-mail-works)
- [Does watching a page keep me signed in?](help:questions#signed-in)
