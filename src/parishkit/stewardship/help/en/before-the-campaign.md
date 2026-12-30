---
title: Before the campaign
audience: staff
group: phase
summary: Set up the campaign, try it in Testing mode, and go live.
pages: []
roles: [administrator]
phase: before
steps:
  set-up: The setup wizard walks through each connection.
  people: Administrators and Staff.
  create: Census, Ministries, a pledge and additional information.
  dates: The invitation, each reminder and the report emails.
  tell-people: The bulletin, a poster with a QR code, and Facebook.
---

An Administrator does these steps, in this order. Most of what you choose can
be changed until you go live. After that, most of
[the campaign's own choices](help:before-the-campaign#create) are locked.

## Set up the system {#set-up}

This is done once, before the first campaign. Then check the parish's details
on [Parish settings](page:parish_settings), its
[Parish logos](page:branding_settings) and its
[Hosted files](page:hosted_files).

> **Ask IT:** Ask your IT person to run the setup wizard, which connects
> ParishSoft, email and, if you want them, Slack and
> [off-site backups](help:off-site-backups).
> [Set up Stewardship](help:set-up-stewardship) covers each step, and
> [Connect ParishSoft](help:connect-parishsoft#first) its ParishSoft part.
> Later, they use [Integrations](page:integrations), and keep the private
> key of the [backup encryption key](help:backup-encryption-key) off the
> server.
>
> Also ask them to have the site
> [watched from outside](help:questions-for-it-staff#outside-monitor).

## Add the people who use the portal {#people}

On [Users](page:users), choose **New user** to add Administrators and Staff.
Ministry leaders come [later](help:before-the-campaign#choices), once the campaign
has its Ministries.

Each person signs in with a Google Account for their own address.
[Signed-in sessions](page:signed_in_sessions) shows who is signed in now.

## Create the campaign {#create}

On [Home](page:index), choose **Create the campaign**. Give its name, its
dates and what it asks: the census, Ministries, a pledge and additional
information. The campaign's Families then load from ParishSoft by themselves,
which takes a few minutes: [Refresh from ParishSoft](page:source_refresh) shows
when they are there.

If you have last year's starting file, you can
[start from it](help:campaign-settings#from-file).

[Campaign settings](page:campaign_settings) holds these choices afterwards.
Once the campaign goes live, or is scheduled to, only its end date,
Ministries, Ministry leader roles and roles that count as active can change
there.

## Choose Ministries and Share options {#choices}

- Choose which Ministries Families see on
  [Campaign settings](page:campaign_settings).
  [Ministries](page:ministries) lists every Ministry, and who leads each of
  this campaign's.
- Then add their leaders: on the Leaders to add tab of [Users](page:users), tick
  the leaders ParishSoft lists and choose **Import selected**. If one isn't
  listed, see [A leader is missing](help:ministries#missing). Email them how to sign
  in once the campaign is live: in Testing mode that email goes to the
  [Testing recipient](help:glossary#testing-recipient).
- [Share options](page:share_settings) are the ways a Family can say it will
  give its pledge.
- Families in the [No-reminders WorkGroup](page:reminder_workgroup) get no
  reminder emails. Use it for duplicate Family records.

## Write the pages and emails {#pages}

Every page and email starts with default text. Change what you like on
[Pages and emails](page:content_catalog). You can add pictures on
[Campaign images](page:artwork_settings).

You can also [ask questions of your own](help:pages-and-emails#questions). Do it
before you go live: after that they can't change.

## Plan the dates and mail {#dates}

On [Dates and mail schedules](page:schedule_settings), choose
**New scheduled email** for the invitation, then for each reminder. Every
reminder goes out after the invitation.
[Campaign calendar](page:schedule_calendar) shows every send by date.

If you started from last year's file, that page
[suggests last year's schedules and report emails](help:mail-schedules#last-year).

Families without email get a letter that your office writes. Prepare it now, and post
it once you have confirmed Production: see
[Prepare postal mail](help:family-directory#postal).

[Report emails](page:report_emails) go to Administrators, Staff and others
you choose. Set up the ones you want here too, with
[New report email](page:report_email_new).

## Try everything in Testing mode {#try}

On [Pages and emails](page:content_catalog), choose **Emails**, then
**Preview and send test** for an email. On
[Campaign settings](page:campaign_settings), choose
**Try the Family form as a chosen Family** to fill the form in yourself.
Everything goes to the
[Testing recipient](help:glossary#testing-recipient), never to a Family.
[Practising in Testing mode](help:testing-mode) says what Testing does, and
what going live deletes.

## Go live {#go-live}

First check [the campaign's own choices](help:before-the-campaign#create),
because most of them lock.

[Go live](page:go_live) takes four steps: Check, Prepare, Confirm Production
and Activation. Starting deletes the Testing data for good. Nothing reaches
Families until you confirm Production. Confirm before the campaign's start date: [Go live](help:go-live#confirm)
says why. Then [post the letters](help:family-directory#letters) to Families without
email. Follow the rest on [Production activation](page:production_progress), then read
[On the opening day](help:during-the-campaign#opening-day).

## Tell people about the site {#tell-people}

Many people come by the bulletin, a poster or Facebook, not by the invitation.
The site's address is this portal's address without /admin/ and what follows it.

- **Before you print:** once Production is confirmed, open the site's address on
  a phone that isn't signed in. Until the opening day it says "This campaign
  hasn't opened yet". If it asks for a Family code before then, the site is
  still in Testing mode: don't announce the address yet.
- **The address:** print it alone on its line, without "www." in front and
  without a period after it.
- **What people need:** their [Family code](help:glossary#family-code), from
  their invitation email or letter. Say whom to call without one, and when: the
  site doesn't show the office's hours.
- **A QR code:** make it from the plain address, never from a link in an email,
  which opens one Family's form. Try it with an iPhone and an Android phone, and
  print the address under it.
- **Facebook and group chats:** post the address from the opening day on.
- **Personal links:** ask people never to post or forward their own link or
  code. It opens their form for anybody.

## Common problems {#problems}

### A test email didn't arrive {#no-test}

Every test goes to the Testing recipient, so look in the Testing recipient's
inbox. Delivered means only that the mail service took it. See
[Send yourself a test](help:pages-and-emails#test), and look the email up on
[Sent mail](help:sent-mail#find).

### Trying an email as real Families is greyed out {#not-ready}

It waits until the Testing rehearsal has started and a full ParishSoft
refresh has made the Family links, and it says why. See
[Try this email as real Families](help:pages-and-emails#chosen).

### A campaign setting can't be changed {#locked}

Most settings lock once the campaign goes live or is scheduled to.
[Once the campaign is live](help:campaign-settings#live) lists what can still
change. A change that says Not applied changed nothing:
[Change status](help:change-status) says why.

### Go live won't start {#go-live-check}

Its first step lists each thing to fix, most with a link to the page that
fixes it. It needs a test email of an invitation or reminder, sent after
the last change to people or settings, and after any Cancel go-live. After
Stop go-live, Check says whether you need a new one. See
[Check](help:go-live#check).
