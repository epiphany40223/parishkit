---
title: Pause and resume mail
audience: staff
group: page
summary: Hold the campaign's email while something is wrong with it, then let it go again.
pages: [delivery_control]
roles: [administrator]
phase: any
specs: [docs/specs/stewardship/admin-portal/spec.md#live-delivery-pause]
---

Pausing holds the campaign's email to Families, its report emails and Ministry
leader emails. In [Testing mode](help:glossary#testing-mode) it holds the
current rehearsal's Testing email, which all goes to the [Testing
recipient](help:glossary#testing-recipient). In Production, nothing goes to
the Testing recipient instead.

Pausing doesn't close the campaign: Families can still respond, and their
confirmation emails wait. Alerts to Administrators and your own test emails
still go out, and so may email already being handed to the mail service.

Each step asks for a reason and shows a preview. Nothing changes until you
confirm it. If you change anything in the form after a preview, preview it
again before you confirm.

The preview of a pause also names an invitation or reminder that is still being
prepared, and the next one still to come. Both wait until you resume. No email
tells you when the time of the next one passes, so remember to resume.

**Failed before they were sent** counts emails whose automatic tries have
ended. They aren't queued or held, and neither waiting nor resuming sends them:
once mail is resumed, [try them again](help:sent-mail#bulk) on Sent mail.

## Resume {#resume}

Choose **Preview resume**. If it is unavailable, the page says what to do first.
Confirm soon after the preview: each Family that answers changes the numbers. If
the page says that the numbers changed, nothing was sent: preview again and
confirm soon.

If it says that a report is being prepared, that can take up to 10 minutes. If it
also says that the report waits until an earlier email is settled, open that email
and say whether it reached its recipient.

Otherwise, if it still says so after 10 minutes, look for a failed report on
[Background work](page:background) and choose "Retry report work".

In Testing mode it releases everything held to the Testing recipient, with no
test email first. In Production, first settle any
email marked Not sure it arrived on [Sent mail](page:deliveries). If the page
asks for a sender check, send a test email first: once it is accepted, you
have 30 minutes to resume.

A change to an email, a date or the sender's settings that is still waiting to
be applied holds the resume, in both modes, so that no email goes out without it. Once its
[Change status](help:change-status) says Applied, open this page again.

If nothing holds the change and it still isn't applied after 20 minutes, the page
lets you resume, but warns you that email then goes out without it. Ask your IT
person first.

If a change to the email ended as Not applied since mail was paused, the page
names it. Make it again before you resume, if it is still needed.

A reminder still to come keeps its time, even if held invitations go out just
before it. The preview says so when one is due within two days. If that is too
soon, move it on [Campaign calendar](page:schedule_calendar) before you resume.

If you go live after the campaign's start, you can't resume until the mail
already due is prepared. [Production activation](page:production_progress)
shows progress.

## After the campaign closes {#closed}

Held invitations and reminders are no longer sent. Under
**Resolve held messages**, release or cancel the held receipts and report
emails; when the last is resolved, the pause ends. Cancelled emails are never
sent, but Families' answers are kept. A change that is still waiting
to be applied holds the release as it holds a
[resume](help:pause-and-resume-mail#resume). Cancel doesn't wait.

## Related {#related}

- [During the campaign: watch the mail go out](help:during-the-campaign#mail)
- [How campaign mail works](help:how-campaign-mail-works#problems)
