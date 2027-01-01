---
title: Go live
audience: staff
group: page
summary: Check the campaign, delete the Testing data and confirm Production, in four steps.
pages: [go_live, go_live_prepare#prepare, go_live_confirm#confirm, go_live_families#testing]
roles: [administrator]
phase: before
---

Going live takes four steps: Check, Prepare, Confirm Production and
Activation. You act three times, as below. Each step updates by itself, so you
can leave and come back.

## Check {#check}

Check lists anything to fix, most with a link to the page that fixes it.
Checking changes nothing. If the campaign's dates have passed,
choose **Review campaign dates**.

Going live needs a [test email](help:pages-and-emails#test) of an invitation
or reminder, sent after your last change. Adding, changing or deleting a user is
a change too, so send the test last of all, once the Ministry leaders are added.
While no invitation or reminder is scheduled, no test can be sent, so Check asks
only for the schedule.

After Stop go-live, Check says whether you need a new test: you do if the test
email was already deleted. After Cancel go-live, you always need a new one.

If you haven't started go-live when the invitation is due, it goes to the
Testing recipient first, once for every Family it would go to. You can start
go-live only once that is done.

Check also lists saved pages and emails to open, check and save again. Of
these, only scheduled emails that can't be sent stop you from going live; put
the Family code or link back first. An email isn't sent just because it is
listed. Fix one listed as not scheduled before you schedule it.

A line says what going live now would do: start at once and send about so many
Family emails, or wait for the start. If the invitation's time is still ahead,
the next line says when it goes out. Who gets mail is checked again when the
mail is prepared, so a later ParishSoft change can change those numbers.

If a line says that going live will stop at its own refresh, settle that on
[System health](page:system_health) and [refresh](page:source_refresh) before
you start; the line goes once a full refresh is accepted.

A line counts the test emails sent with real Families' sign-in codes, such as
[an email tried as real Families](help:pages-and-emails#chosen), and names the
inbox. The codes keep working after you go live, so delete those emails. The
line doesn't stop you from going live, and it stays after you delete them.
Starting go-live clears the count.

If the campaign was created from
[last year's file](help:campaign-settings#from-file), the last line under
**Campaign setup** says how many things there are to check in it, and opens the list.
It doesn't stop you from going live. A line stays after you change its text, and the list
is gone once the campaign goes live.

**View Testing responses** lists the Families whose Testing answers will be
deleted. Testing responses and emails don't count once the campaign is live.

Going live ends Testing. If the campaign waits for its start, Cancel
go-live on Production activation brings Testing back until then; Family
codes and links keep working. Once the campaign starts, Testing can't come
back.

Choose **Check readiness and public web address**. Its result for the web
address shows above the buttons. Once everything passes,
choose **Start go-live**. Its dialog lists what will be deleted. An export of
Testing answers that is still being made is cancelled.

If the dialog says that something changed since the check, check again. That
also happens while somebody tries the Family form, so ask them to stop first.

Apply ends every Testing sign-in and starts deleting the Testing data, which
can't be restored, even if you stop. Family codes and links keep working, so a
code or link in a Testing email then opens that Family's real form.

While going live, most campaign settings, Share options, Dates and mail
schedules, Pages and emails, and Report emails are locked. Each says what can
change once you confirm. To change something before that, stop go-live. Users,
Ministry leaders, Ministry roles, the No-reminders WorkGroup and the parish
settings can still change: that stops nothing.

Leave the campaign images and the email account alone until you have confirmed.

> **Ask IT:** If the public web address check fails, wait a minute and try
> again. If it fails again, ask your IT person to check the site's URL and its
> DNS record.

## Prepare {#prepare}

This step runs by itself: **Delete Testing data** (with the files exported
from Testing answers), then
**Refresh ParishSoft data**, then **Check Family links**. Each box says Not
started, In progress, Done or Failed. Nothing reaches Families until you
confirm Production. Going live makes no Family links itself: loading
ParishSoft data makes them.

- **Retry** tries a failed deletion again and changes no data. If it fails
  again, call your IT person. No invitation email has gone to any Family.
- **Refresh and check again** appears only when this step asks for a new
  refresh: it gets current ParishSoft data, adds any missing Family link and
  checks the links again. It doesn't delete Testing data again.

If this step says that the refresh was refused because some counts fell too far,
open [System health](page:system_health) from there. If the change is right,
accept it there once: this step then goes on by itself, or asks for one more
refresh. If not, put it right in ParishSoft first, then choose Refresh and check
again.

If this step says that a background worker isn't running, it may stand still
until the worker runs again. Open [System health](page:system_health) from there
and ask your IT person. You don't need to stop go-live.

Scheduled ParishSoft refreshes are held while you go live, until an hour after
the refresh and deletion finish, and for three hours at most. If the hold
ends before you confirm, choose Refresh and check again.

If this step says that the test email no longer shows what goes out, a
campaign image, the email account, or the From name, From address or Reply-to
address changed after you started. Don't wait for the step to finish: [Confirm
Production](help:go-live#confirm) would refuse. Stop go-live, or put the email
account, name or address back. Every page says it too.

## Confirm Production {#confirm}

This step shows what confirming would do now: whether the campaign starts at
once or is scheduled, when the invitation goes out, and the emails due at once.

Confirm at least a day before the start date. Until the campaign
starts you can still cancel. If you confirm on the start date or later, the
emails due go out at once, and going live can't be cancelled. The campaign
never goes live by itself: every page says when it waits for you.

Choose **Confirm Production** and type Production. Before anything reaches
Families, it checks readiness and the site's public web address again, and
refuses if anything shown changed. It also refuses if any Testing data was
made after the deletion: stop go-live and start it again, which deletes that
too.

If a campaign image, the email account, or the From name, From address or
Reply-to address changed after you started, the test email no longer shows
what goes out. No test can be sent while going live, so stop go-live, send a
new test email and start again. Prepare and the notice on every page say so at once.

An email account, name or address can also be put back as it was; an image can't.
Once it is, the message goes and going live continues.

From the campaign's start, Families can open the form and emails go out.
This can't be undone once the campaign starts.

## Stop go-live {#stop}

Until you confirm, **Stop go-live** returns to Check. The campaign stays a
Testing draft, and deleted Testing data is not restored. If your test email was
deleted too, Check asks for a new one. Every Family code and link keeps working.

## Testing responses {#testing}

[Testing responses](page:go_live_families) lists the Families that still have
Testing responses to delete. Going live deletes those responses, not the
Families or the Family codes they use once the campaign is live.

## Related {#related}

- [Before the campaign: try everything in Testing mode](help:before-the-campaign#try)
- [Before the campaign: go live](help:before-the-campaign#go-live)
