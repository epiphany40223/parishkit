---
title: When something goes wrong
audience: staff
group: phase
summary: What you may see on a bad day, what it means, what to do, and when to call your IT person.
pages: []
roles: [administrator]
phase: during
covers:
  - src/parishkit/stewardship/runtime_ingress.py
specs:
  - docs/specs/stewardship/admin-portal/spec.md#live-delivery-pause
---

While emails go out, never restart or update the site. Never record an email as
not sent unless Google's email log shows it: a Family could get it twice. The one
exception is under "Not sure it arrived" below.

Print this page before the campaign, with your IT person's phone number on it.
When you call, read out what the page says, word for word.

## This portal doesn't open {#closed}

Families probably can't get in either. What they submitted is safe, and emails
still due go out once the site runs again. If a Family calls with the form open,
ask it to leave the page open and choose Submit again later.

- **"We're updating the site":** an update is running, or the site has stopped.
  Ask your IT person at once which it is. Call again if an update takes an hour.
- **Nothing opens, or the browser warns that the site isn't safe:** don't click
  past the warning. Try on a phone with its Wi-Fi off. If it opens there, the
  site is fine, and the problem is in your building's network.
- **It doesn't open on the phone either:** call your IT person at once. If the
  site runs on a computer in your building, first see whether power and internet
  work there.
- **"Sign-in temporarily unavailable":** try again after ten minutes, then call
  your IT person. The alert "Sign-in rate limiter unavailable" means the same.
  Families can't use their code meanwhile, and emails may wait, but the links in
  the emails still work.

  If you got this page by choosing "Open form", it can also mean that too
  many wrong codes came from your own network: Families on other networks can
  still sign in. See [When Family codes are paused](help:families-and-codes#paused).
- **An alert says that the site is not responding:** try this portal and the Family
  form. If one doesn't open, call your IT person at once. If both open, do nothing.

## No emails go out {#stopped}

[Mail queue](page:mail_queue) says why. If the top of the page says Testing mode,
emails go only to the Testing recipient.

- **A sending limit, or "Sending is paused after a mail outage":** do nothing.
  Sending goes on by itself. Call your IT person if an outage lasts an hour, or a
  limit a day.
- **"Waiting longer than usual to retry":** one or two need nothing. If there are
  many, [pause mail](page:delivery_control) and call your IT person. After about
  17 hours they show as Failed.
- **Emails show Failed:** nothing sends them by itself. Once the cause is fixed,
  [send them again](help:sent-mail#bulk).
- **An alert says "Scheduled work is overdue":** if a send is in progress, call
  your IT person when **Remaining** doesn't go down within ten minutes and the page
  names no pause and no sending limit. If no send is in progress,
  [System logs](page:logs) says what is late.
- **An alert says that the clock was set back:** call your IT person at once. If
  the time is wrong now, nobody can sign in here, and emails can be refused, until
  it is corrected. If it is right, waiting emails go out by themselves later:
  [System health](page:system_health) says when. Families can still use the form.
- **"The mail sender is halted":** call your IT person at once. When the cause is
  fixed, settle each email marked
  [Not sure it arrived](help:when-something-goes-wrong#unsure), then choose
  **Clear the halt** on [System health](page:system_health).
- **"Live campaign email delivery is paused":** the line at the top says who
  paused it. Ask them before you [resume it](help:pause-and-resume-mail#resume).
- **"Invitation email stopped":** the other Families get nothing until you choose
  **Send to the rest**. If the text is wrong, correct it first.

## The invitation has a mistake {#mistake}

Emails already sent keep working, but can't be called back or corrected from this
site: use the bulletin or your usual parish email. For the other Families:

1. On [Pause and resume mail](page:delivery_control), give a reason, choose
   **Preview pause** and confirm. Wait until Still sending shows 0.
2. Settle each email marked
   [Not sure it arrived](help:when-something-goes-wrong#unsure). Until then a new
   text can't be applied, and you can't resume.
3. Correct the text on [Pages and emails](page:content_catalog), under
   **Emails**. Wait until the change says Applied. If it waits, it says why.
   Another mistake? Correct it only after that.
4. Go back, choose **Preview resume** and confirm. They get the new text. If the
   button is unavailable, the page says what is still missing. If it says that the
   numbers changed, nothing was sent: preview again and confirm soon.

- **The reply address is wrong:** pause, correct **Reply-to address** on
  [Outgoing email addresses](page:integration_settings/email), send the test
  email that the pause page asks for, then resume.
- **The end date is wrong:** pause, change **Campaign end date** on
  [Campaign settings](page:campaign_settings), then resume. If the review refuses
  the date, it says which email to settle or move first.

## "Not sure it arrived" {#unsure}

The site never sends such an email again by itself. Until you settle it, its
Family gets no reminder.

1. Choose the line at the top of the page that counts these emails, then open the
   email.
2. Look for it in the Sent folder of the sending mailbox. If it is there, answer
   "It was sent".
3. If it isn't there, that proves nothing: many mailboxes keep no copy of these
   emails. Ask your IT person to look in Google's email log.
4. Only if that log shows that it never went out, answer "It was not sent", then
   Yes to "Send it again?". If you choose No, the Family doesn't get it, unless
   the email's text is corrected or you choose
   [Send to the rest](help:mail-queue#stop).
5. If nobody can tell about an email to a Family, leave it, unless it holds up
   others: mail is paused or halted, a corrected text waits, or you need Send to
   the rest. For a corrected text, pause mail first, or the old text can go out.
   Answer "It was not sent", then Yes. At worst, it arrives twice.
6. If you can't choose Yes, the page says why. For a stopped send, choose No: Send
   to the rest then emails this Family too. If the Family has answered, can't be
   emailed or has a later reminder, the campaign has ended, or a report's recipient
   is being removed, choose No: that frees the others.

   For any other reason, call your IT person.
7. If nobody can tell about a report, a test, a notice or a leader's email, leave
   it, unless mail is halted. A report also holds up paused mail or a waiting
   change. Then answer "It was not sent". For a report or a test, choose No. For
   a leader, once mail is running, apply Email Ministry leaders
   again on
   [Users](page:users).

If there are many, call your IT person first. For those that Google's log shows
never went out, choose **Record as not sent** on [Sent mail](page:deliveries).
That sends nothing: once mail is running, select them again under Failed and
choose **Send again**, or those Families get no invitation and no reminder.

## Emails come back {#bounces}

"Delivery failed" messages arrive at the **From address** set on
[Outgoing email addresses](page:integration_settings/email), not at the Reply-to
address. The site can't see them, so somebody has to read them.

Don't forward them: they can hold the Family's code and link. Pass on only the
Family's name and the address.

Read the reason:

- **The address doesn't exist or is closed:** [report the
  bounce](help:sent-mail#bounced) on the email's page, for each Family that has
  this address. This email isn't sent again. If a Family has no other address that
  works, write it down and give it its
  [code by phone](help:phone-calls-and-paper-forms#getting-in). Then
  [correct the address](help:refused-addresses#correct) in ParishSoft.
- **The domain wasn't found:** the part after the @ is wrong. Do the same as for an
  address that doesn't exist.
- **Delivery is delayed, or will be tried again:** wait, and don't report it. The
  email may still arrive. If it doesn't, a later message says that it failed.
- **The mailbox is full:** don't report it. The Family doesn't have this email:
  give it its code by phone.
- **"Blocked", "spam" or "policy":** the address is fine, so don't report it. If
  several say so, [pause mail](page:delivery_control) and call your IT person.

## Alerts that usually need nothing {#quiet-alerts}

Call your IT person if one keeps coming, or where it says so here.

- **"Sign-in rate limiter state was lost":** usual after an update or a restart. If
  there was neither, tell your IT person.
- **"Sustained Admin sign-in abuse":** many sign-ins failed, and the site slows them
  down. If somebody listed on [Users](page:users) is still refused after fifteen
  minutes, call your IT person.
- **"Sustained Family sign-in abuse":** the same for Families. If they say that
  their code or link is refused, call your IT person. A Family that is told to wait
  ten minutes can use the link in its email meanwhile.
- **"Report figures did not verify":** no answers are lost. The figures are made
  anew with the next answer or ParishSoft refresh.

## The form and ParishSoft {#form}

- **It is slow:** that is usual while emails go out. If Families call about it,
  [pause mail](page:delivery_control). If it is still slow 20 minutes after the
  last email, call your IT person.
- **System health says that a Family pressed Submit and the system failed:** call
  your IT person at once. That page says whether nothing was saved or only the
  Ministry changes are missing. Tell the Family that you will call back once it is
  fixed: trying again may not help before.
- **Families see "temporarily unavailable", but this portal opens:** if a red line
  at the top says that the Family portal is closed,
  [Family portal availability](page:family_portal) says who closed it. Ask them,
  then choose **Reopen the Family portal** there. If there is no red line, call
  your IT person at once.
- **Families see "Something went wrong":** the page also says "This page couldn't be
  shown just now." Ask them to try again in a few minutes. If it goes on, or
  several Families call, call your IT person at once.
- **A ParishSoft refresh fails or is late:** the campaign goes on with the data from
  before. Look into it once the emails are sent.
- **An alert says that the campaign has fewer Families:** look in ParishSoft. If
  they are missing by mistake, put them back, then choose **Refresh now** on
  [Refresh from ParishSoft](page:source_refresh).
