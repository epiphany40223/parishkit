---
title: Report emails
audience: staff
summary: See the emails about the campaign that go to Administrators, Staff and others, and a saved copy of each one sent.
pages: [report_emails, report_email_send, report_email_send_item, daily_digest_snapshot, weekly_digest_snapshot, weekly_digest_item]
roles: [administrator, staff]
phase: any
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/components/report-copy/
---

A report email tells Administrators, Staff and others how the campaign is
going, once or on a schedule. It is made of blocks, such as the campaign
totals or the open Additional information requests. Report emails keep
sending for a while after the campaign ends, as their schedules say. Times of day are your
computer's, and the list updates itself.

## Change a report email {#change roles=administrator}

Choose **New report email** to add one, or a report's name to edit it. The
icons under **Actions** preview, edit, test, send now, pause, resume or delete
a report:

- Send now sends it at once, outside its schedule.
- Pause stops its sends until you resume it. Sends missed meanwhile aren't
  made later.
- Delete stops its sends for good. Its past sends stay listed.
- Send a test to me sends one copy only to you (in Testing, to the Testing
  recipient). It isn't a send of the report.

When a report's Status is Needs attention, choose **Check it on Sent mail**.
Once the campaign is archived, its report emails stop sending and can't
change.

## Open a saved copy {#copy}

Open a report's past sends, then choose **Saved copy** beside a send. It shows
the figures and requests exactly as the email reported them: later responses
and ParishSoft changes never change it. **Show the email as it was sent**, at
the end, shows the email itself.

Each listed request opens what the Family wrote, as it was then, with its
current state. To follow it up, choose
**Open this request on Additional information**.

A Daily or Weekly report sent before report emails replaced them opens a
saved Daily report or Weekly report page. It shows what that email reported;
a Weekly report also checks each request's current status.

## In Testing mode {#testing}

While the site is in [Testing mode](help:glossary#testing-mode), every report
email goes only to the [Testing recipient](help:glossary#testing-recipient).
Its figures and requests are those of the campaign's current Testing
rehearsal, and so are a preview's and a test's. Going live deletes the saved
copies of reports sent in Testing.

A request you decide in Testing counts as it would in Production: one you
accept is To handle, and one you ignore or mark Handled is left out. A pledge
a reviewer edited counts at the reviewer's value, as on Financial
stewardship.

While go-live is in progress, Send now and Send a test to me are refused. Try
again once it has finished or been stopped.

**Compared with past campaigns** is left out, because it never counts Testing
answers.
