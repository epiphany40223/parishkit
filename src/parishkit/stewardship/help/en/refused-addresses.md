---
title: Refused addresses
audience: staff
group: page
summary: See the addresses that refuse campaign email, and clear one once its mailbox works again.
pages: [delivery_refusals, delivery_refusal#clear]
roles: [administrator]
phase: during
---

When the mail service says an address doesn't work, campaign email stops going
to it for that Family. A refusal for another reason, such as a policy or a
sending limit, sets no address aside: the email is
[tried again](help:sent-mail#one). An address marked **Bounce reported** was
reported on an email's page instead, and is set aside the same way.

Report a bounce only if it says that the address or its domain doesn't exist, or
that the address is closed, not for a full mailbox, nor if it says blocked, spam
or policy: [Report a bounce](help:sent-mail#bounced) says why. If one was reported
for such a reason, [clear it](help:refused-addresses#clear) and say so there.

On [Sent mail](page:deliveries), **Review refused addresses** opens this list
and counts the unresolved ones, and an email's "address refused" mark opens
it for that Family alone.

## Read the list {#list}

Each row is one refusal of an address: when it was refused, the Family's name
in the latest ParishSoft data, and its Family DUID. The same address can have
more than one row. Sorting by Family or Family DUID keeps each Family's
addresses together, and Families the latest ParishSoft data no longer has come
last.

- **Exact Family DUID** shows one Family's addresses.
- **Open email** shows the email that recorded the refusal. It can still show
  Delivered: another address of the Family accepted it, or every address
  accepted it and then bounced. Its page says when nobody in the Family has it.

## Correct an address {#correct}

Choose **Open email** and read the top of the page. If it is an invitation that
shows Failed, because the mail service refused every address, correct the address
at once. A new one then goes out by itself while the campaign is open, unless the
Family has answered.

For any other email, note that the next refresh after a correction takes the
address off this list. Nothing here then shows that the Family may still lack its
code. So go in this order:

1. If the page doesn't say to give the Family its code, only correct the address.
   If it does, write the Family down: this email isn't sent again.
2. Give the Family its code, by phone or by letter, and ask for the right address.
3. Correct the address in ParishSoft. If you haven't reached the Family yet, keep
   it on your own list. Don't let this wait past the next reminder.

## Clear a refusal {#clear}

First check with the Family that the mailbox works again. Choose the address
to open its page. Say how you checked and tick the confirmation: until you
do both, **Clear verified refusal** is unavailable.

Clearing itself sends no email and removes only this refusal. The same address
can have other refusals that still stop email to it, so check the list
afterward.

An email can follow by itself, though. If a Family's invitation failed
because the mail service refused every address, clearing one lets a new
invitation go out while the campaign is open, unless the Family has answered.
It has the same code and link. A bounced invitation isn't sent again.

The latest reminder, if it was skipped because no address could get it, goes out
then too.

## Related {#related}

- [During the campaign: watch the mail go out](help:during-the-campaign#mail)
- [How campaign mail works](help:how-campaign-mail-works#none)
