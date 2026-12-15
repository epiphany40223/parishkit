---
title: Pages and emails
audience: staff
summary: Write the Family pages and the emails, and send yourself a test.
pages: [content_catalog, content_edit, content_revision, content_delete, campaign_mail, campaign_mail_families]
roles: [administrator]
phase: before
---

Every Family page and email starts with default text. You can change any of
them, but you don't have to.

## Edit a page or email {#edit}

Choose a Family page's name, or Edit beside an email. Choose
**Preview changes** to see a fictional sample, then choose Apply. The old text
is kept for past campaigns. Schedules that send the email switch to the new
text. Families who already got it don't get it again, and a
[stopped send](help:mail-queue#stop) stays stopped.

**Reset to the default text** fills in the default. Nothing changes until you
apply it.

You can edit once the campaign is live, but not while go-live or other
campaign work is running.

## Invitations and reminders {#emails}

Each can have several emails, and each mail schedule chooses one. An email no
schedule sends can be deleted.

Re-save recommended means the saved text has markup that sending removes:
preview and apply it again to store the cleaned version. A scheduled email
marked Can't be sent until fixed blocks going live until its Family code or
link is put back.

## Say how many Families have responded {#responded}

In an invitation or reminder, `families_responded` inside double braces shows
how many campaign Families have responded, for example 212. It counts as the
Response dashboard does and names nobody.

The number is the count at the email's scheduled time, or when its first email
was planned if that is later, such as when you go live after that time. Every
Family gets the same number. If mail is paused, the number stays the same when
it resumes, so it can be a few days old.

Samples and tests show the count when you make them. In Testing, every count is
of the Testing answers.

The number can be 0 or 1, so write a sentence that reads well with any number,
such as "Families who have already responded: 212". In an Initial invitation
it is normally 0, and the editor warns you. Pages, the confirmation email and
report emails can't use it.

## Send yourself a test {#test}

**Preview and send test** shows a fictional sample with a TEST banner.
**Send this test email** sends it to the
[Testing recipient](help:glossary#testing-recipient), even before the
campaign starts. Accepted means the mail service took it, not that it arrived.

Going live needs one accepted test of an invitation or reminder that a
schedule sends, made since the last saved change.

## Send to chosen Families {#chosen}

While the campaign is a Testing draft, the test page of an email a schedule
sends also links to
**Send this email to chosen real Families (Testing recipient only)**. Enter up
to ten Family DUIDs, choose **Check these Families**, then send.

Each carries that Family's real code and link, has a TEST banner and goes
only to the Testing recipient. Tests can be sent before the campaign starts,
once the ParishSoft data is current and a full ParishSoft refresh has made the
Family links. They don't count toward going live.
