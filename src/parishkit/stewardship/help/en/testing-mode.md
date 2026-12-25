---
title: Practising in Testing mode
audience: staff
group: intro
summary: Try the whole campaign before it goes live, with no email to Families and nothing written to ParishSoft.
pages: []
roles: [administrator, staff]
phase: any
specs:
  - docs/specs/stewardship/background-processing/spec.md#mode-routing
  - docs/specs/stewardship/architecture/spec.md#testing-use-of-real-credentials
---

Until the campaign goes live, the site is in Testing mode. You can try
everything: the Family form, the emails, the review lists and the reports. No
Family is emailed, and nothing is written to ParishSoft. Going live deletes
what you tried, so practise freely.

## Where the email goes {#email}

Every campaign email goes only to the
[Testing recipient](help:glossary#testing-recipient): invitations, reminders,
receipts, report emails and emails to Ministry leaders. Each one is marked as
a test and names who it was meant for. Notices about the system still go to
the Administrators.

The Testing recipient is chosen when the site is set up. Administrators see
it in [Parish settings](page:parish_settings).

Scheduled invitations and reminders still wait for their dates. A test an
Administrator sends goes at once:
[a test to themselves](help:pages-and-emails#test),
[an email tried as real Families](help:pages-and-emails#chosen), or
[one Family's invitation](help:family-directory#link-email).

## Try the Family form {#form}

A few minutes after the campaign's Families are loaded from ParishSoft, its
Testing rehearsal starts. Then each Family's real code and link open its
form, until the campaign's end date, even before its start. Administrators,
and Staff designated to see pledges, can also
[fill in the form for a Family](help:family-directory#open-form).

Don't give a code to a Family before go-live: what it enters is deleted.

## Practise the review work {#review}

What is entered in Testing fills the review lists and the reports, and you
can decide it to practise. A download made from it says Testing.
[Update ParishSoft](help:update-parishsoft) writes nothing, and
[Campaign comparison](page:campaign_comparison) never counts Testing answers.

## Going live {#go-live}

[Going live](help:go-live#check) deletes everything entered in Testing, with
every decision made on it and the exports made from it. It ends every
Testing sign-in, but keeps every Family code and link. So a code or link in a
Testing email then opens that Family's real form: delete those emails.

## In Production {#production}

From the campaign's start, Families can open the form, and the invitation and
reminders go to them. Report emails and Ministry leader emails go to their
own recipients. A sample test still goes to the Testing recipient, with a
sample code that opens nothing.

Once the campaign starts, Testing can't come back. While it waits for its
start, [Cancel go-live](help:production-activation) brings Testing back.

## Related {#related}

- [How Stewardship works](help:getting-started#modes)
- [Before the campaign: try everything in Testing mode](help:before-the-campaign#try)
- [How campaign mail works](help:how-campaign-mail-works#testing)
