---
title: Pause and resume mail
audience: staff
summary: Hold the campaign's email while something is wrong with it, then let it go again.
pages: [delivery_control]
roles: [administrator]
phase: any
specs: [docs/specs/stewardship/admin-portal/spec.md#live-delivery-pause]
---

Pausing holds the campaign's email to Families, its report emails and
Ministry leader emails. Families can still respond; their confirmation emails
wait. Alerts to Administrators and your own test emails still go out, and so
may email already being handed to the mail service.

Each step asks for a reason and shows a preview. Nothing changes until you
confirm it.

## Resume {#resume}

Choose **Preview resume**. In [Testing mode](help:glossary#testing-mode) it
releases everything held to the Testing recipient. In Production, first settle
any email marked Not sure it arrived on [Sent mail](page:deliveries). If the
page asks for a sender check, send a test email first: once it is accepted,
you have 30 minutes to resume.

## After the campaign closes {#closed}

Held invitations and reminders are no longer sent. Under
**Resolve held messages**, release or cancel the held receipts and report
emails; when the last is resolved, the pause ends.
