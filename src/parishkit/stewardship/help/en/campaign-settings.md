---
title: Campaign settings
audience: staff
group: page
summary: Choose what the Family form asks and when the campaign runs.
pages: [campaign_settings, campaign_create#create, campaign_setup_upload#from-file, content_history#history, content_history_revision#history]
roles: [administrator]
phase: before
---

Campaign settings decide what the Family form asks (the census, Ministries, a
pledge and additional information) and when the campaign runs. Each setting
is shown once.

The page text and emails, the mail schedules and the share choices each have
a page of their own in the Campaign setup menu:
[Pages and emails](help:pages-and-emails),
[Dates and mail schedules](help:mail-schedules) and
[Share options](help:share-options).

## Create the campaign {#create}

Before the first campaign, Home offers Create the campaign. It makes the
campaign a draft in [Testing mode](help:glossary#testing-mode): Families see
nothing, and no email reaches a Family, until you go live. Every page and
email starts with default text. The campaign's Families and Family codes come
with the next full ParishSoft refresh.

The campaign's time zone starts as your browser's, when the list has it, and
you can choose any other. You can change it on Campaign settings while the
campaign is a draft.

To begin with last year's texts, pictures, settings and mail schedules, see
[Start from last year's file](help:campaign-settings#from-file).

Once the campaign is created, change its
[pages and emails](help:pages-and-emails),
[share options](help:share-options),
[mail schedules](help:mail-schedules) and
[images](help:campaign-images), then [go live](help:go-live).

## Start from last year's file {#from-file}

Use the file that last year's site gave you under
[Finish the campaign](help:finish-the-campaign#starting-file).

1. On **Create the campaign**, choose **Start from last year's file**, choose the
   file, then **Check this file**. Nothing is used yet. If you already typed something
   below, the site asks first, because the file's settings take its place. The campaign
   can't be created until the file is checked or you choose **Start fresh**.
2. Read what the site says is in it. **Please check** names each text that holds an
   address, a telephone number, a date or a year, with the words found. The site can't
   find everything, such as a month in another language or "2/8", so read every text
   once.

   You can read **Please check** and **Not taken over** again later:
   [Pages and emails](page:content_catalog) links them until the campaign goes live,
   and so does the first step of [Go live](help:go-live#check).
3. Choose **Use this file**. The form is filled in from it. The dates are last year's,
   a year later. If that start has passed, the start date is empty: choose one. Check
   the dates, the Families, Ministries and funds, and everything else.
4. Under **Colors, dates and logos**, this site's own are chosen. Last year's change the
   whole site.
5. Choose **Create the campaign and continue**, read the review, then choose Apply.

Last year's mail schedules and report emails are then suggested on
[Dates and mail schedules](help:mail-schedules#last-year). The site forgets the file
when the campaign goes live.

If something is different:

- The file didn't arrive whole: the connection was too slow or broke off. The
  largest file, 28 MB, needs an upload speed of about 1.6 Mbit/s and then takes three
  minutes. Try again on a faster connection.
- ParishSoft has changed since: a Ministry, fund or Family group with another name
  or number isn't chosen. Choose it again in the form, unless the page says that it
  is no longer in ParishSoft. A fund may also be inactive there.
- The file is older than a year: no date or year is filled in, and the campaign's name
  is still last year's. Change it.
- The starting file changed in another tab or session: somebody chose another file.
  Reload the page.
- **Start fresh** on the file's page forgets the file. You can choose it again until the
  campaign is created. After that, last year's file can't be used any more.

## Change a setting {#change}

A setting that can't change now is greyed out where it is, and its i button
says why. Choose **Save** to review all your changes on this page at once; a
small change shows one line for each setting. Then choose Apply. Nothing is
saved until you apply and the review says Applied.

In the campaign wizard, **Save and continue** saves and opens the next step.

If a message says that the page changed in another tab or session, somebody
changed a setting after you opened it. Copy what you want to keep before you
reload the page. A user added or changed meanwhile doesn't matter.

If you switch off Census, Ministry or Financial stewardship or **Collect additional
information**, the text of its page is kept. Families see it again when you switch
the choice on. Without Financial stewardship, the commitment and comparison
periods, their funds and your own [share options](help:share-options) are not kept.

If a message says that the Family form shows a page without its saved text, choose
**Save**. You don't have to change anything else. Like any saved change, this
ends an earlier [test email](help:pages-and-emails#test): if you had sent one,
send a new one.

On a draft that has mail schedules, change the dates and time zone on their
own: Save then reviews them with the schedules. Days are in the campaign's time
zone, send times in your computer's.

## Choose the commitment period {#period}

With Financial stewardship on, set the
[commitment period](help:glossary#commitment-period): one year, such as
January 1 to December 31, 2027. Set it before going live, because it locks
then. Check that the comparison period doesn't overlap the commitment period: a
pledge dated in both would count in both.

If you start fresh, **Create the campaign** suggests both periods from the
campaign's start date. A campaign that starts in January to March gets that
calendar year, any other the next one, and the comparison period is the year
before.

From last year's file, both periods are last year's, a year later. Change them
if your parish pledges for other dates.

## Choose the roles that count as active {#active-roles}

ParishSoft may list people in a Ministry who aren't active in it, with a role
such as Inactive. With Ministry stewardship on, untick the roles that don't count
under **Roles that count as active**. Each shows how many
memberships have it, and **No role given** is for memberships without a role.

A Member is in a Ministry while one of their roles there is ticked. Otherwise the
Family form doesn't ask about it, but offers it to join. Roles that are new in
ParishSoft count until you untick them. A Ministry leader role always counts, so
its box stays ticked.

You can change this while Families answer. No answer is deleted, and Staff find
every request on [Ministry requests](help:ministry-requests).

A Family whose form is open can still submit it. A new choice to join or stop a
Ministry, or to take back such a request, is left out if this changes whether the
Member is in it, and the Thank You page tells the Family.

## Change the Ministry leader roles {#leader-roles}

A Ministry leader is someone with one of the ticked **Ministry leader roles** in
ParishSoft. Each role shows how many people have it, in any Ministry. Don't tick a
role that ordinary members have, such as Active or Member, unless you want all of
them to be leaders.

If ParishSoft names no leaders, give each leader a role such as Chairperson on
their Ministry in ParishSoft. Then [refresh the ParishSoft
data](page:source_refresh) and tick that role here.

When you change the roles, the review says how many people will lose or
gain Ministries, and how many Ministries will have no leader. It counts from the
ParishSoft data as of the time it shows. While you set up the campaign in Testing
there is no review: after you save, look at Leaders by Ministry on
[Ministries](page:ministries).

Its numbers can be lower than those beside the roles. It counts only this
campaign's Ministries, and leaves out inactive Members, who can't lead, and people
who gain or lose nothing.

A leader with [no usable email](help:ministries#email) in ParishSoft counts here
too, but can't sign in.

You can apply the change even if the review can't count, and you can change it
back later. [Ministries](page:ministries) shows who leads each Ministry now.

## Choose at least one Ministry {#ministries}

With Ministry stewardship on, choose at least one Ministry under **Included
Ministries**: **Save** waits until you do, and you can't go live without one.
When you create the campaign, you can leave this for later. A click without Ctrl
(Cmd on a Mac) drops every other choice, so check the count under the list.

While you set up the campaign in Testing, the next step then names the Ministries
you removed and added.

## Once the campaign is live {#live}

The settings lock when the campaign goes live or is scheduled to. Then only
its end date, Ministries, Ministry leader roles and roles that count as active
can change, and a Ministry change is reviewed on its own. Families see an added Ministry at their next
visit. Once the campaign closes, only the two kinds of roles can change.

If you choose an earlier end date, the campaign closes when that day ends and
can't be reopened. Until then, you can choose a later date.

You can't add back a Ministry that is no longer in ParishSoft unless ParishSoft
lists it again.

A Family whose form is open when you remove a Ministry can still submit it. The
Ministry is left out of its response, and the Thank You page tells the Family.
A Family that first submits while a Ministry is removed is left out of
[Memberships to renew](help:memberships-to-renew) for it, even if you add it
back, until it submits again.

The same goes for a Family that submitted before you added a Ministry. If your
Ministry memberships end each year,
[look for those in ParishSoft](help:memberships-to-renew#added).

## Other choices on this page {#more}

- **Try the Family form as a chosen Family**: in Testing mode, once the
  Initial invitation has a schedule, this opens
  [Try this email as real Families](help:pages-and-emails#chosen).
- **See Content history**: read-only samples of the campaign's pages and
  emails, now and before.

## Find what a page or email said before {#history}

1. On Campaign settings, choose **See Content history**.
2. Choose the page or email. A text you deleted is under **Removed pages and
   emails**.
3. **Versions** lists every saved version, the newest first, with who saved
   it. Choose one to see it with a made-up Family's details.

An email you changed on its schedule, under Dates and mail schedules, was saved
as a new email. Look for its old words under the other email of that type in the
list.

Nothing here changes a text. To use old words again, open **Saved text, to
copy** under the version, copy its **HTML source**, and paste it over the HTML
source in the text's editor on [Pages and emails](help:pages-and-emails#edit).

For an email, copy the subject too, and the plain-text version if somebody wrote it
by hand. Don't copy an email's words from the sample above the saved text: every
Family would then get the made-up name.

## Related {#related}

- [Before the campaign: create the campaign](help:before-the-campaign#create)
- [Before the campaign: choose Ministries and Share options](help:before-the-campaign#choices)
- [Testing mode and Production](help:getting-started#modes)
