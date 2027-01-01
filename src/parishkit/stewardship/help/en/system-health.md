---
title: System health
audience: it
group: page
summary: See whether mail, ParishSoft refreshes, backups and the services are working, and act on a fault.
pages: [system_health]
roles: [administrator]
phase: any
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/critical-live.html
  - src/parishkit/stewardship/accounts/templates/stewardship/system-health-panel-backups.html
  - src/parishkit/stewardship/accounts/templates/stewardship/system-health-panel-debug.html
  - src/parishkit/stewardship/accounts/templates/stewardship/system-health-panel-mail.html
  - src/parishkit/stewardship/accounts/templates/stewardship/system-health-panel-resave.html
  - src/parishkit/stewardship/accounts/templates/stewardship/system-health-panel-source.html
  - src/parishkit/stewardship/accounts/templates/stewardship/system-health-panel-source-form.html
  - src/parishkit/stewardship/accounts/templates/stewardship/system-health-panel-version.html
  - src/parishkit/stewardship/accounts/templates/stewardship/system-health-loaded-tip.html
  - src/parishkit/stewardship/accounts/templates/stewardship/parishsoft-doubled-memberships.html
  - src/parishkit/stewardship/accounts/templates/stewardship/parishsoft-unlisted-giving.html
  - src/parishkit/stewardship/accounts/templates/stewardship/parishsoft-unlisted-owner.html
  - src/parishkit/stewardship/jobs/clock_health.py
  - src/parishkit/stewardship/jobs/incident_ends.py
  - src/parishkit/stewardship/jobs/update_health.py
---

The line at the top says whether everything is working. Each area below is a
tile with its state, Working, Warning or Error, and a one-line summary. Tiles
that need attention are open, and the page never opens or closes one by
itself. Open or close any tile to see its details; the tiles keep their order.

The page updates every 10 seconds, and every 30 seconds after the first hour.
Families the form cannot open and Pages and emails to re-save are checked
about every 5 minutes.

After three failed checks in a row, the line and every tile say Not current,
with what was last known, and the page keeps trying until a check works
again. Watching the page doesn't extend your sign-in.

For an Administrator without IT knowledge,
[When something goes wrong](help:when-something-goes-wrong) says in plain words
what to do first, and when to call you.

## Notice of critical problems {#critical}

Every page shows Administrators the critical problems of the past 24 hours, at
its top, until somebody acknowledges them. If one happens while a page is open,
**New critical problem** appears under the menu, or at the top right on a
narrow screen, within about half a minute. You don't need to reload the page.

Choose it to see the problem at the top of the page you are on. What you typed
stays. The button goes by itself when the problem ends or another Administrator
acknowledges it.

## Mail {#mail}

**Why sends are waiting** lists every reason Family email waits now.
Deliberate waits keep the tile Working: an Administrator's pause, this
server's daily limit, Gmail's sending limit, preparation that failed at
go-live or is held while a campaign change is applied, retries after a
temporary refusal, and, in Testing, Family links that a full ParishSoft
refresh has not made yet.

The tile's summary names the first wait that holds. When Gmail refuses mail at
its own limit, sending waits until the time shown. After a mail outage,
sending pauses for a while, then tries again by itself. An email a mail server
refused for now is tried again by itself at the time shown.

An invitation or reminder still waiting when the campaign closes won't be sent:
it is cancelled by itself, and the tile says so.

While the scheduler or the background worker isn't running, the tile says which
emails may wait for it. Once it runs again, those that still apply go on by
themselves: don't send them again. The Error itself is in the tile Version and
services.

A pause after a mail outage is a Warning. A halted or stopped mail sender, an
open alert "Email sending failed", preparation that failed at go-live, or a
refused address that could not be set aside is an Error.

When a mail sender is halted, first look at what the tile says. If the mail
service [refuses the emails themselves](help:system-health#emails-refused),
follow the steps there. Otherwise the cause is usually in Google Workspace: the
sending mailbox, its key, or the SMTP relay rule.

1. Choose **Clear the halt** to see whether the mailbox still signs in. Nothing
   starts until you confirm. If the button stays greyed, ask the server
   operator.
2. Fix the cause. Before anybody replaces the key, ask the server operator to
   check the server's date and time: if they are wrong, Google can refuse a good
   key. If you can't find the cause, ask the server operator.
3. Then confirm. The waiting emails that still apply go out by themselves: to hold
   them, [pause mail](page:delivery_control) before you confirm. If the cause is
   still there, sending stops again.

While the alert "Email sending failed" is open, waiting emails are tried again
by themselves, unless a sender is halted, none is running, or mail is
[paused](page:delivery_control). An email marked Failed on
[Sent mail](page:deliveries) is not.

If emails still wait after an hour, ask the server operator, who should first
check the server's date and time: if they are wrong, Google can refuse every
email until they are corrected.

The error ends by itself after emails go through again, so it can stay a while
when none is due. After a halt, only a Family or report email counts.

The server sends at most 9,750 emails in any 24 hours, under the 10,000 that
Google's relay allows, and keeps 200 for receipts, reports and alerts. So
Family invitations and reminders stop at 9,550 and continue by themselves as
the count falls.

The server runs two mail senders by default, on one line while they are in
the same state. Running means sending, or ready with nothing due.

Halted means a fault that waiting can't fix, such as a mail password that no
longer works, an SMTP relay rule that doesn't allow this server, or a mail
service that [refuses one email after
another](help:system-health#emails-refused).

Once it is fixed, **Clear the halt** starts sending again, after a mailbox
check passes, every email that may have arrived is settled and no change to the
emails is still waiting to be applied. Restarting the
mail sender on the server clears it too, but doesn't wait for a changed text:
[pause mail](page:delivery_control) first.

Not running means a sender has not
reported for more than three minutes, or keeps restarting.

The alert about a halt stays open until the halt is over and the mail service
accepts a Family or report email. If none is due, send yourself a test of a
report email, which can't be sent while mail is paused.

If sending halts again while the alert is open, the alert comes again, 15
minutes or more after the last one.

## Mail that waits for you {#mail-waits}

Two alerts, by email and in Slack if you use it, tell you that mail goes out
only after you act. This page's Mail tile shows both.

The alert "Preparing mail after going live failed" means that no invitation,
reminder or report email goes out until this is done:

1. Open [Production activation](page:production_progress) and choose
   **Retry**.
2. If it fails again, ask the server operator.

The alert comes again once a day until the preparation is done.

The alert "Email of a send failed before it was sent" is about an invitation,
reminder or report email. It holds back no other Family's email:

1. If mail is paused, [resume it](page:delivery_control) first.
2. Open [Sent mail](page:deliveries) and choose "Failed (before it was sent)"
   under Delivery. Select the emails and choose [Try again
   now](help:sent-mail#bulk). If one has no box, its page says why.
3. An email that couldn't be prepared isn't on Sent mail. Open
   [Background work](page:background), show the failed tasks, open its task
   and choose "Retry preparation" or "Retry report work".
4. If it fails again, ask the server operator.

If many failed, ask the server operator for the cause first. If many couldn't
even be prepared and the [Mail queue](page:mail_queue) offers **Stop this
send**, that and **Send to the rest** are quicker than retrying each task.

You get one alert, however many emails fail. It comes again once a day while
one is left that can still be sent. An email whose Family has answered or can't
be emailed any more doesn't count, nor does an invitation or reminder after the
campaign's end.

Each alert ends by itself, and another message tells you so. This one ends 30
minutes after no such email is left. Mail that only waits because it is paused
or stopped raises neither.

## The mail service refuses the emails {#emails-refused}

When the mail service refuses the emails to three Families in a row and
accepts none in between, all Family email halts and an alert goes out: "Email
sending failed". The Mail tile shows the mail service's code. None of the
refused emails was sent.

1. Find the cause. It may be the email's text, which can look like spam, or the
   sender's settings. Your IT person can look up the code.
2. Change it before you clear the halt. Otherwise the emails to a few more
   Families are refused before sending halts again.
3. Choose **Clear the halt**.

If you changed the text of an invitation or a reminder on [Pages and
emails](page:content_catalog), every Family that is still due it gets it with
the new text by itself, also those whose email failed.

If you didn't change the text, the waiting emails go out by themselves. One
that was refused and still waits goes out at its own next try, not at once:
that can be up to 12 hours away.

Without a new text, emails marked Failed are never tried again by themselves:
[send them again](help:sent-mail#bulk) on Sent mail. A Family whose invitation
failed then gets no reminder until the invitation is sent again.

A confirmation that failed must be sent again too. A test that failed isn't
sent again: send another. Leader emails and alerts don't wait for this halt.

The alert is resolved once the mail service accepts a Family or report email
again. A leader email or the alert's own email doesn't resolve it.

## ParishSoft refresh {#refresh}

A [full refresh](help:refresh-from-parishsoft) re-reads everything from
ParishSoft. The summary says how current the data is (“Data as of” is when
the newest data was read) and whether ParishSoft answers, or why refreshes are
waiting. Daytime full refreshes wait while Family emails are being sent, and
run when the send ends. All scheduled refreshes are held during a
[go-live](help:go-live).

If the tile says ParishSoft refuses the API key, waiting won't help. Get a
working key from ParishSoft, [replace the key](help:connect-parishsoft#key),
then [refresh](page:source_refresh).

If the tile says ParishSoft sent data this site can't use, ParishSoft answered,
but usually a record in it, such as a gift, has to be corrected there. Ask the
server operator, who can look for the cause. Once it is corrected,
[refresh](page:source_refresh).

A refresh that would remove too many Families, Members, Ministry memberships or
email addresses at once is refused, and the data is kept. Every later refresh is
refused too, until the drop is fixed in ParishSoft or accepted.

After a check in ParishSoft, **Accept this change once**, under the refused
counts, lets the next full refresh through if no count falls further. A
refusal can be accepted only once, and one that found no Families or no
Members never. The server operator can still accept one from the server in an
emergency.

### Many memberships end on one day {#memberships-end}

ParishSoft stops sending a Ministry membership once its end date has passed. If
all the parish's memberships end on one day, expect the refresh of the next day
to be refused. If only many of them do, it may be.

Either can happen even when everything on [Memberships to renew](page:memberships_to_renew)
is renewed: that list leaves out Families that didn't answer and Ministries that
the campaign doesn't ask about.

Waiting doesn't end it. Until you accept it, nothing typed into ParishSoft since
then becomes Confirmed or Renewed. The lists where Staff look for that say that
the site isn't taking in ParishSoft's new data.

1. If the refusal is more than an hour or two old, choose **Refresh now** on
   [Refresh from ParishSoft](page:source_refresh) first, and wait until that
   refresh is refused too. The counts are then today's.
2. Under the refused counts, choose **Accept this change once**. This only opens
   the counts.
3. Look at which counts fell too far. Go on only if Ministry roster entries is
   the only one.
4. In ParishSoft, look up some Members whose membership is missing. The end date
   must have just passed, and the membership was meant to end or is still to be
   renewed. Memberships to renew still shows the end dates from before.
5. Compare the After count with the number the page says should be left. It counts
   the memberships whose end date hadn't passed in the data the site has. One
   renewed since that data was read isn't in that number, so After may be higher.
   If After is far below it, more is missing than what ended: don't accept it.
6. If both are right, tick the box and choose **Confirm: accept this change
   once** straight away.

An acceptance is lost if any count falls further before the next refresh, even by
one, such as an email address that somebody removed. The next refresh is then
refused again, and the tile names that count with both numbers. Start again at
step 1.

Don't accept it if Families, Members or email addresses fell too far as well, or
if the missing memberships had a later end date or none. Find out first what
happened in ParishSoft.

### Fewer Families in the campaign {#families-lost}

A smaller loss goes through. If the campaign then has more than 5 percent and at
least 10 Families fewer than in the week before, the tile shows a Warning with
both counts, and one alert goes out. Families that are gone get no email and
can't sign in.

1. Look in ParishSoft for the missing Families.
2. If they are missing by mistake, put them back, then choose **Refresh now** on
   [Refresh from ParishSoft](page:source_refresh). Don't wait for the next
   scheduled refresh if an email is due soon.
3. If the loss is right, there is nothing to do.

A Family that returns after the invitation went out gets it then, by itself. Its
code and link stay the same.

The Warning ends by itself when most of them are back, or after a week. No
message tells you that it ended. If the campaign loses more Families, another
alert goes out. Once the campaign is closed, there is no such warning.

### Memberships ParishSoft holds more than once {#doubled-memberships}

ParishSoft can hold a Member's membership in a Ministry twice, with the same
role and start date, for example after many dates were corrected at once. The
site then uses the one that ends last. One without an end date counts as the
last.

The tile says how many there are and lists the first 20. Nothing stops working,
but the extra ones can confuse people in ParishSoft:

1. Look up the Member in ParishSoft by the DUID, and open the Ministry.
2. Delete the extra membership. Keep the one with the right end date.

The list is up to date again after the next refresh.

## Backups {#backups}

In Production, [off-site copies](help:off-site-backups) that are not set up
are a Warning, since every backup then stays on this server; in Testing the
summary only says so.

For some minutes after each backup, this section says that the newest backup is
not copied off-site yet. That is normal. It can take longer while the server's
internet connection is bad, also after an update that failed and was put back.
If no copy is made within six hours, this section shows a problem, and an alert
goes out.

The page sees only finished backups. A failed scheduled backup leaves no
record, and neither does a copy made outside this application, so the page
can only say that none has finished since a given time. The schedule is set
on the server, so there is no “next backup” time; the backup runbook
describes the nightly schedule.

A backup refused because the server has no usable
[backup encryption key](help:backup-encryption-key) is an Error: no backup is
taken until the server operator installs the parish's public key. The error and
its alert end when a backup has finished again.

A backup sealed to a different key than the one before it, or than the one
set, is a Warning until someone checks it.

**Take a backup now** asks the server, which checks for requests every five
minutes and waits for a Family email send, or an update of the server, to
finish. A request not picked up within 30 minutes never runs. An update
usually takes longer, so a request made during one usually never runs: ask
again after it.

A backup follows the usual retention rules, and adds to the server's disk use
until they remove it.

## Debug logging {#debug}

Debug logs can hold Families' personal information, so debug logging on in
Production is a Warning: nothing stops working, but turn it off. In Testing it
may be on on purpose, and the tile stays Working.

**Turn off debug logging**, offered while a service logs in debug form, sets a
switch every service reads within about a minute, without restarting. Lines
already written stay, and so do lines a service writes as it starts, before it
first reads the switch.

Only the server operator can clear the switch, offline, with `pk-stewardship
debug-off-clear`, or remove the setting for good by recreating the services
without it. In Testing, **Allow debug logging again** clears the switch too.

## The other tiles {#other}

- Families the form cannot open: see [its
  topic](help:families-the-form-cannot-open).
- Pages and emails to re-save: a saved page or email has markup that is cleaned
  whenever it is shown or sent; re-save it to store the cleaned version. An
  invitation or reminder whose Family code or link is only in that markup
  can't be sent: going live waits for a scheduled one, and a live campaign
  refuses its sends.
- Version and services: each service's version and last start. Different
  versions usually mean an upgrade did not finish. A service removed from the
  server is listed as not running for up to a day.
- A Family whose submit failed, a Slack alert that failed, a slow Family form,
  the server's free disk space and a clock that was set back show there too:
  see below.
- Version and services also says which version a person put the site back
  from, if any, and when updates are on hold for the campaign or turned off.
  Somebody chose that, so the tile stays Working;
  [Updates](page:updates) shows the settings.
- It says, too, when updates wait until
  [off-site backups](page:integration_settings/backup) are set up, and names a
  new version that isn't installed yet.
- A notice there says when the server can't use the saved update settings, and
  what you can do. The tile stays Working. See
  [Put unusable settings right](help:updates#repair).

## A Family could not submit {#submit-failed}

When a Family presses Submit and the system fails, nothing is saved and the
Family is asked to call the parish office if it keeps happening. Version and
services turns to Error and links the Family, and Home, email and Slack say
so too.

Look at the latest review decisions on the Family's requests, a common cause.
Then report the problem to the server operator with the Family DUID and the
time. When several Families failed, [System logs](page:logs) names them all.
Trying again may not help a Family until the cause is fixed.

The problem ends when the Family submits, when an Administrator acknowledges
it, or after a day. If a Family still has not submitted, contact them.

Sometimes only the Family's Ministry changes are lost, and the rest of the
response is saved. Version and services says so.

1. Ask the Family which Ministries they want to join or leave.
2. In [Ministry requests](help:ministry-requests#add), add what is missing and
   ignore what they no longer want.
3. For a New Member, choose **Open form** in the [Campaign Family
   directory](page:family_directory) and make the changes there instead. Add
   takes only Members in ParishSoft.
4. Report the problem to the server operator, then acknowledge it. It doesn't end
   when the Family submits again.

## A Slack alert failed {#slack-alert}

When the newest alert to Slack failed, Version and services turns to Warning.
Alerts are also emailed to every Administrator. If the Mail tile shows a
problem too, those emails may be late.

1. In Slack, check that the channel still exists and that your app is in it.
   If the app was removed, invite it again.
2. If the channel is gone, or that isn't the cause, open
   [Slack notifications](help:integrations#slack) and check the channel ID, or
   paste a new bot token.

If the server's internet connection is down, there is nothing to repair in Slack.
Alerts that could not leave the server wait, and come late, in order, once the
connection is back. One that still can't leave after a day fails.

The warning ends when a later alert arrives in Slack, or when you change the
channel or the bot token. A change doesn't prove that alerts arrive: the next
alert does. After a repair in Slack alone the warning stays until that alert,
which may be a while.

## The Family form is slow {#family-slow}

Version and services shows how long opening the form and Submit took in about
the last 15 minutes. It is measured at the server, so a slow phone or
connection adds to it.

Forms that Staff open for a Family, and forms opened in Testing, count too. A
refused Submit, such as one with an answer missing, doesn't count. A try that
failed does, so these figures don't show whether the form opens.

The tile turns to Warning when one of the two was done at least 10 times and
more than half took longer than 5 seconds. It leaves out the newest requests,
so it can come up to five minutes after the figures. No email or Slack alert
goes out.

A response is saved once the Family sees the Thank You page. A try that has
to wait 25 seconds for its turn ends before anything is saved: the Family is
asked to try again, and any answers stay on their page.

1. Look at whether invitations or reminders are going out. If so, wait: the
   form is usually quicker once they are sent. Until then, don't change
   settings or refresh from ParishSoft.
2. If Families call about it, you can
   [pause all campaign email](page:delivery_control) and resume it later.
   Confirmation emails wait too, until you resume.
3. If the warning still shows 20 minutes after the last email went out, or no
   emails were going out, tell the server operator.

The warning ends by itself, at most about 20 minutes after the form is quick
again.

When the table says "(not read)", there is no warning either. Look again a
little later: that alone is no fault of the form. On the server's command
line, `pk-admin`, it always says so.

## The server's disk is filling up {#disk}

Version and services shows how much of the server's disk is free. The figure
is up to about a minute old.

- Filling up is a Warning: backups and updates may soon fail. It shows when
  less than 10 GB is free. On a large disk, or with large backups, it shows
  earlier.
- Nearly full is an Error: the site may stop. It shows when less than 5% of
  the disk is free, but at 2 GB on a small disk and 5 GB on a large one.

Ask the server operator to free some space or enlarge the disk. When it is
nearly full, ask at once. The problem ends by itself, within about a minute of
enough space being free.

An alert, “The server disk is filling up”, also comes by email, and in Slack if
you use it:

- at once when the disk is nearly full.
- otherwise once the disk has been low for an hour, since an update or a backup
  needs room for a while.
- again once a day while the disk is low.

Another alert tells you when there is enough space again: 2 GB more than the
limit, or a day above it. This page may show no problem before then.

An [outside monitor](help:questions-for-it-staff#outside-monitor) is told only
when the disk is nearly full. It hears “not ok” until there is 2 GB more than
the limit, or until ten minutes after the disk was last nearly full.

Neither the page nor the alert can warn you of:

- a separate disk that holds only the database or the backups. If the settings
  put the database or the backups on another path, the tile says so.
- a separate disk that holds the server's program images.
- a disk that fills within minutes, or one that is failing.
- a site that a full disk has already stopped, since this page then doesn't
  open and no alert goes out.

So the server operator should still watch the disk on the server itself.

"Free disk space could not be read" is no warning. If it stays, tell the server
operator. On the server's command line, `pk-admin`, it always says so.

## The server's clock was set back {#clock}

When the server's clock goes back by more than five minutes, Version and
services turns to Error, and an alert comes by email, and in Slack if you use
it: “The server clock was set back”.

1. Ask the server operator to check the server's date and time now.
2. If they are wrong, nobody can sign in here with Google, and email can be
   refused, until the operator corrects them. Time synchronization is the best
   way. This can't wait for the end of a send.
3. If they are right, the clock was ahead before. Administrators may have to sign
   in again. Work and email queued before that start again by themselves when the
   clock has caught up. The tile says when.
4. If the clock went back by more than a day, don't just wait: emails could go
   out far too late. [Pause mail](page:delivery_control) and ask the server
   operator for help.

The Family form keeps working in either case.

The alert comes once. Another message tells you when the clock has caught up.
If the clock goes back again before that, no new alert comes, but the tile shows
the new time.

## Links in alerts {#alert-links}

Most alerts, by email and in Slack, end with a link to the page that shows the
problem. Sign in first if you're asked to. If the link in Slack can't be
tapped, copy the address into your browser.

## When an alert ends {#alert-ends}

While a problem lasts, most alerts come again, less and less often, down to
once a day. A few come only once, such as “Campaign preparation cleanup failed”,
so no new message doesn't mean that the problem is over. For most problems a
last message says RESOLVED when it is.

If email was stopped meanwhile, you normally get only the newest email about
each problem. That may be RESOLVED alone, which also says when the problem began.

A few alerts end without a message, after six hours without a new failure:

- “Background task failed”
- “Report figures did not verify”
- “System operation requires attention”
- “A refused email address could not be set aside”

The site can't tell whether the cause of these is gone. So look into the first
alert, and don't wait for another message. Home still lists the problem for 24
hours, or until you acknowledge it. If it happens again after the six hours, a
new alert comes at once.

“A ParishSoft refresh left fewer Families in the campaign” comes once and ends
without a message too: when most of the Families are back, or after a week.

If it happens again soon after an alert, the next message can take a while. It
covers everything since the last one. System logs shows each failure at once.

## Alerts about updates {#update-alerts}

Where automatic updates are set up, two alerts can come by email, and in Slack
if you use it:

- “The server could not update Stewardship”: an update failed, the server
  could not install updates for a day, or updates kept being put off (see
  below). See whether the site opens. If it doesn't, call your IT person at
  once. If it does, read the line about updates on [Home](page:index), which
  says what to do.
- “The server may have stopped looking for updates”: no check for updates has
  worked for three days or more, or its report can't be used. The site keeps
  working, but newer versions, security fixes among them, may not be
  installed. Ask your IT person to look at the updater on the server.

[Updates](page:updates) shows when the server looks for updates.

If the server is set to check once a week, that second alert waits ten days.
If checks for updates are turned off, it doesn't come for missing checks.

An alert comes again, once a day at most, while somebody must act on it. A
version that failed is told once, since the server then waits for a newer one.
If it then can't install any update, the alert comes again.

When a person puts the site back from a version that worked, no update
failed, so no alert comes once that is recorded on the server. Home and
Version and services say which version it was.

The server doesn't install that version again by itself, only a newer one. If
the update had failed first, it still counts as failed.

When the server no longer reports the problem, one more alert says RESOLVED.

An update put off because the site was busy sends nothing until it has been
put off on three nights. The server keeps trying at each update time, and
nothing else waits for it.

When the server can't tell whether the site is busy, it doesn't update, and
tries again 15 minutes later. It alerts only if it still can't tell at its
next update time, a day or more later.

If an update fails or stops partway and somebody must put it right, the server
tells you itself, even while the site is down. That alert says how the update
ended, the versions, and whether the site is running. “Stewardship is not
working after an update” means nobody can use the site: call your IT person at
once.

The site alerts you again only if the problem lasts a day. The server's own
alert isn't in Sent mail, and no RESOLVED alert follows it.

## When this page can't tell you {#outside}

Alerts stop when the services that make them stop. An outside monitoring
service that asks the site's /status address notices that: see
[How do I hear that the site itself has
stopped?](help:questions-for-it-staff#outside-monitor)

## Related {#related}

- [For Administrators: keep the system running](help:for-administrators#system)
- [During the campaign: when something looks wrong](help:during-the-campaign#wrong)
- [Questions for IT staff](help:questions-for-it-staff)
