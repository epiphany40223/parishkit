---
title: Report emails
audience: staff
group: page
summary: See the emails about the campaign that go to Administrators, Staff and others, and a saved copy of each one sent.
pages: [report_emails, report_email_send#copy, report_email_send_item#request, daily_digest_snapshot#daily, weekly_digest_snapshot, weekly_digest_item]
roles: [administrator, staff]
phase: any
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/components/report-copy/
---

A report email tells Administrators, Staff and others how the campaign is
going, once or on a repeating schedule. It is made of blocks, such as the
campaign totals, the response funnel or the open Additional information
requests, and goes to the people chosen for it.

No report email has what Families answered to your parish's own questions.
Administrators and Staff read those answers on
[Answers to your questions](page:question_answers).

Each repeating report says in the list until when it is sent. The ready-made
Daily counts up to the end of the day before, so its last email covers the
campaign's last day. The Weekly's last email is the first one after the end.

Answers that Staff enter from paper later are in neither. To report them, an
Administrator edits the report so that it repeats until the site is taken
down, or chooses Send now: for the Daily, the day after the answers were
entered.

Times of day are your computer's, and the list updates itself every 30 seconds.

The campaign's mail to Families is on
[Dates and mail schedules](page:schedule_settings). Alerts and receipts
aren't report emails.

## Change a report email {#change roles=administrator}

Choose **New report email** to add one, or a report's name to edit it. The
icons under **Actions** preview, edit, test, send now, pause, resume or delete
a report:

- Send now sends it at once, outside its schedule. It is unavailable while a
  change to an email or to the report's recipients waits to be applied. If
  nothing holds the change, it only warns you after 20 minutes, unless the
  change takes a recipient off the report.
- Pause stops its sends until you resume it. Sends missed meanwhile aren't
  made later. A send still owed from before the pause goes out when you
  resume, to those who didn't get it, and Resume says so first.
- Delete stops its sends for good, and can't be undone: to stop it for a
  while, pause it. Its past sends stay listed.
- Send a test to me sends one copy, as it would be sent now, only to you (in
  Testing, to the Testing recipient). It isn't a send of the report.

The list says “0 people now” when nobody is in one of a report's groups. All
Staff leaves out everyone who is an Administrator.

A report goes to an outside address until you take that address off, even if
its owner becomes a Ministry leader.

Once you remove a recipient, an email that is still waiting to go to that person
isn't sent. The other recipients get theirs. Until the change is applied, the
report shows Sending and can't be changed. Sent mail says what the email waits for.

When a report's Status is Needs attention, choose **Check it on Sent mail**.
If its email failed before it was sent, open that email and
[try it again](help:sent-mail#delivery). You can often edit or delete the
report instead, which cancels that email.

After such an edit, the report is sent again with your changes, if that send
is still in its schedule: at once, or when you resume a paused report. Don't
choose Send now as well. A failed Send now isn't sent again by itself.

Once the campaign is archived, its report emails stop sending and can't
change.

Report emails added from [last year's file](help:mail-schedules#last-year) go only to
All Administrators or All Staff. Add other people here.

## Open a saved copy {#copy}

Open a report's past sends, then choose **Saved copy** beside a send. It shows
the figures and requests exactly as the email reported them, drawn from what
was saved when the email was made: later responses and ParishSoft changes
never change it.

Times are in your computer's time zone. **Show the email as it was sent**, at
the end, shows the email itself.

Each listed request opens its own page, a
[saved request](help:report-emails#request).

A Daily or Weekly report sent before report emails replaced them opens a
saved Daily report or Weekly report page. It shows what that email reported;
a Weekly report also checks each request's current status.

## A saved request {#request}

A saved request is one request as the report email listed it: the Family,
when they submitted it and everything they wrote, as it was when the email
was made. Its current state is checked when you open the page. While the
request still exists, **Open this request on Additional information** shows
it as it is now.

## A saved Daily report {#daily}

Its chart and table hold every campaign day up to the end of the report day,
and its totals are that day's figures. The email's own table showed the last
five days and every date that mailing covered, from the same saved report.

Campaign dates are in the campaign's time zone, which the page names; times of
day are your computer's.

When the Daily report's schedule included Compared with past campaigns, the
page shows that part as it was emailed: this campaign on the report day
beside last year and the average of the imported past campaigns. Importing or
removing a past campaign later doesn't change it.

Like the email, it holds totals only, so a figure that could single out fewer
than 5 pledging Families shows Withheld. The pledge distribution is only on
[Campaign comparison](help:campaign-comparison).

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

While go-live is in progress, Send now and Send a test to me are refused, and
report emails can't change. Try again once it has finished or been stopped.

**Compared with past campaigns** is left out, because it never counts Testing
answers.

## Related {#related}

- [During the campaign: send report emails to Staff](help:during-the-campaign#reports)
- [How campaign mail works](help:how-campaign-mail-works)
