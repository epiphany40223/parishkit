---
title: Go live
audience: staff
group: page
summary: Check the campaign, delete the Testing data and confirm Production, in four steps.
pages: [go_live, go_live_prepare, go_live_confirm, go_live_families]
roles: [administrator]
phase: before
---

Going live takes four steps: Check, Prepare, Confirm Production and
Activation. You act three times, as below. Each step updates by itself, so you
can leave and come back.

## Check {#check}

Check lists anything to fix, most with a link to the page that fixes it.
Checking changes nothing. Going live needs a
[sample test](help:pages-and-emails#test) of an invitation or reminder, sent
after your last change; emails sent to real Families while testing don't
count. If the campaign's dates have passed,
choose **Review campaign dates**.

A line says what going live now would do: start at once and send about so many
Family emails, or wait for the start. **View Testing responses** lists the
Families whose Testing answers will be deleted.

Going live ends Testing. If the campaign waits for its start, Cancel
go-live on Production activation brings Testing back until then; Family
codes and links keep working. Once the campaign starts, Testing can't come
back.

Choose **Check readiness and public web address**. Once everything passes,
choose **Start go-live**. Its dialog lists what will be deleted. An export of
Testing answers that is still being made is cancelled.

Apply ends every Testing sign-in and starts deleting the Testing data, which
can't be restored, even if you stop. Family codes and links keep working, so a
code or link in a Testing email then opens that Family's real form. Campaign
settings lock while going live.

> **Ask IT:** If the public web address check fails, ask your IT person to
> check the site's URL and its DNS record.

## Prepare {#prepare}

This step runs by itself: **Delete Testing data** (with the files exported
from Testing answers), then
**Refresh ParishSoft data**, then **Check Family links**. Nothing reaches
Families yet.

- **Retry** tries a failed deletion again and changes no data.
- **Refresh and check again** appears only when this step asks for a new
  refresh: it gets current ParishSoft data and checks the links again.

Scheduled ParishSoft refreshes pause while you go live, until an hour after
the refresh and deletion finish, and for three hours at most. If the pause
ends before you confirm, choose Refresh and check again.

## Confirm Production {#confirm}

This step shows what confirming would do now: whether the campaign starts at
once or is scheduled, and the emails due at once.

Choose **Confirm Production** and type Production. It checks everything again
and refuses if anything shown changed. It also refuses if any Testing data was
made after the deletion: stop go-live and start it again, which deletes that
too. From the campaign's start, Families can
open the form and emails go out. This can't be undone once the campaign
starts.

## Stop go-live {#stop}

Until you confirm, **Stop go-live** returns to Check. The campaign stays a
Testing draft, and deleted Testing data is not restored.
