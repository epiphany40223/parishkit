---
title: Held emails
audience: staff
group: page
summary: Decide the emails a restore held, so no Family gets the same email twice.
pages: [held_emails]
roles: [administrator]
phase: any
---

After a restore, invitations and reminders that may already have gone out are
held, so they aren't sent twice. Holds nobody decided before the site was
released after the restore stay in force until you decide them here. Home
links here while any hold is undecided. A held email is never sent unless you
choose to send it again.

For each send, choose:

- **Assume these were sent** when the mail service's sent log shows they went
  out. They aren't sent again.
- **Send these again** when they didn't go out, or a second copy is
  acceptable. The ordinary schedule sends them, with each Family's same code
  and link: a restore never changes them.

A Family that can't be emailed yet gets an email you send again once it can,
unless a later reminder takes its place.

A Family whose invitation is held gets no reminders until the invitation is
decided; deciding it lets them go out again. Each decision is final, and is
kept in [System logs](page:logs).

## Restore review {#restore-review}

After the site is put back to an earlier backup, it stays closed until an
Administrator releases it from the Restore review page, which takes every
other page's place. Families can't sign in, no Family email is sent, and
Staff and Ministry leaders see a notice that the site is being restored.

The top of the page says what to do, and the notice above it links the last
step, **Release the site**. The rest of the menu, Find a Family and any
notice of critical problems are back after the release.

Anything recorded after the backup was taken is not in the restored data:
Family responses, changes made by Staff or Administrators, emails sent and
ParishSoft refreshes. The page shows when the backup was taken and when the
site was restored.

In Production, choose **Find emails that may have gone out**. It holds the
invitations and reminders that were due and aren't recorded as sent, and
sends nothing. Compare each held send with the mail service's sent log for
the time since the backup, then decide it as above.

In Testing, with no current campaign, or when no email needs a hold, there is
nothing to decide: release the site.

An email that was being handed to the mail service when the backup was
taken isn't held. The page says how many there are; after release, settle
them from the delivery warning on Background work.

**Release the site** stays unavailable while an email still needs a hold:
find them again if more appear, for example after a ParishSoft refresh.

Release opens the site as it was restored, and a campaign start or close
date that passed during the review then takes effect. Undecided emails stay
held, and you decide them on Held emails afterwards (Home links it). The
release is kept in System logs.

> **Ask IT:** If **Release the site** says a campaign change or a purge is
> still running, ask whoever manages the server.

## Related {#related}

- [How campaign mail works](help:how-campaign-mail-works#problems)
- [During the campaign: watch the mail go out](help:during-the-campaign#mail)
