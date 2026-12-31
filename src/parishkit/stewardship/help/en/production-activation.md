---
title: Production activation
audience: staff
group: page
summary: Follow the campaign once Production is confirmed, and cancel a scheduled go-live.
pages: [production_progress]
roles: [administrator]
phase: during
---

This page follows the campaign once Production is confirmed. It updates by
itself, so you can leave and come back.

Now email the Ministry leaders how to sign in, on [Users](page:users). While
the site was in Testing mode, that email went to the Testing recipient.

## A campaign that went live at once {#active}

The boxes show **Go live**, **Prepare initial emails** and **Sending**.
Scheduled mail waits until the preparation finishes. Prepared doesn't mean
delivered: follow delivery on [Sent mail](page:deliveries).

If preparation fails after its automatic retries, **Retry** may be offered:
it tries again and repeats no work already done. If it fails again, call your
IT person now: no invitation goes out until this is fixed. Without Retry, the
page points to [System logs](page:logs) for the cause: call your IT person
then too. The campaign stays live.

If you confirmed before the invitation's time, the page says when it goes out.

## A scheduled campaign {#scheduled}

A campaign confirmed before its start date follows the mail schedules from its
start. The page says when the invitation goes out. While mail is
[paused](page:delivery_control), it says that the invitation waits until mail is
resumed.

Until the campaign starts, **Cancel go-live** is offered while live mail
delivery is not paused. Give a reason, then choose Apply, or choose **Keep it
scheduled**.

Cancelling cancels the mail not yet sent and makes the campaign a Testing
draft again, so its settings can change. Testing data deleted earlier is not
restored, and going live again starts from Check, with a new
[test email](help:pages-and-emails#test).

If letters with Family codes are already posted, those codes then open the form
in Testing mode, even before the campaign starts. What a Family enters there is
deleted when you go live again.

Emails to Ministry leaders that have not been sent are cancelled too, soon
afterwards. The counts in the dialog leave them out. Once you have gone live,
look at **Last emailed** on the Email leaders tab of [Users](page:users), and
email those leaders again whose email was not sent.

## Read the counts {#counts}

For a campaign that went live at once, under **Preview compared with
preparation outcomes**, **Confirmed preview** is what Confirm Production
counted when you confirmed, and **Prepared** is what the background work has
set up. Family counts are taken as each group of Families is prepared.

The Daily and Weekly Admin message counts are the report emails made later,
including any cancelled since, and stay partial until that work finishes. If
preparation restarted, its counts use the settings of that run.

## Related {#related}

- [During the campaign: watch the mail go out](help:during-the-campaign#mail)
- [Before the campaign: go live](help:before-the-campaign#go-live)
