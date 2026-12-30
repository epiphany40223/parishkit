---
title: Set up Stewardship
audience: it
group: phase
summary: The setup wizard's steps, what each one needs, and what finishing setup does.
pages: []
roles: [administrator]
phase: before
covers:
  - src/parishkit/stewardship/accounts/setup_help.py
  - src/parishkit/stewardship/accounts/setup_wizard.py
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-backup.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-branding.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-cancel-form.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-cancel.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-confirmation.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-credential.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-finishing-failure-step.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-finishing-failure.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-finishing-status.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-finishing-step.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-mail.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-navigation.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-notification.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-signout-dialog.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-slack-off.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-source-status.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-source.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-step.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-test-actions.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-test-failed.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-test-status.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-unavailable.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-wizard.html
  - src/parishkit/stewardship/accounts/templates/stewardship/setup.html
---

**Requires:** the Administrator role, and the sign-in that started setup.

The setup wizard collects what the system needs before it can run: the
parish profile, outgoing email through Google Workspace, the Testing
recipient, Slack alerts if you want them, the parish logo, who may sign in,
the ParishSoft connection and, if you want them, off-site backups. You
create the campaign after setup finishes.

A parish with last year's starting file doesn't use it here, but
[when it creates the campaign](help:campaign-settings#from-file).

What you save is temporary until setup finishes, and the system stays in
Testing mode, so no Family gets anything. Only the sign-in that started
setup can continue it: another sign-in can't resume it, and signing out
cancels it and clears what was saved.

The sign-in's inactivity and time limits apply, and a page that updates
itself doesn't count as activity.

While setup is in progress in another sign-in, **Start setup** isn't
available. The page says when that sign-in was last used and from when you
can start a new setup if it isn't used again. To start sooner, cancel setup
in the browser where it was started. The page updates itself.

If the page says that setup is finishing in another sign-in, wait: it can
finish by itself in a few minutes. The page also says from about when you
can start a new setup if that one doesn't finish.

Make two Google changes at least a day before you start, since Google can
take up to 24 hours to apply each: domain-wide delegation and the SMTP
relay service. Google Workspace connection, below, describes both.

**Continue setup** opens the next step that still needs work, and the list
of steps opens any step that is done. A step that can't open yet says what
to save first.

At the top, each step says which one comes next. Its button says "Continue
to" and that step's name until you change something, and then "Save and
continue". "Leave setup" opens the setup overview, where you can continue or
cancel setup. The steps you saved stay as long as this sign-in does.

## How keys are kept {#keys}

The ParishSoft API key, the Google Workspace key and the Slack bot token are
each stored encrypted for this setup only, and never shown again, not even
to you. The wizard's own checks and tests use them, but the system starts
using them only when setup finishes. Saving one sends no email or Slack
message.

Until then, enter a new one at its step to replace it. A key saved for
settings you have changed since must be entered again. After setup, an
Administrator replaces each from Integrations.

## Parish profile {#parish}

The parish's name, website, time zone and office telephone, and its online
giving page if it has one. Families see the name, the website and the
telephone on the campaign's pages and emails. The campaign you create later
has a time zone of its own.

## Outgoing email settings {#mail}

Campaign email is sent as one licensed Google Workspace mailbox, by the
service account you connect at Google Workspace connection, through the
Google Workspace SMTP relay service. Enter the **Delegated mailbox**, the
**From address** Families see (the mailbox, or a "Send mail as" alias
verified in it) and the **Reply-to address** for their replies.

These are public settings only. The key and a test email are separate
steps, and both are required.

## Testing recipient {#testing}

The system starts in Testing mode and stays in it until an Administrator
goes live. In Testing mode every email goes to this one address instead of
to Families, a test for a chosen real Family too, with that Family's real
details. Use a parish mailbox that only trusted people read. The address
can't be changed after setup.

## Google Workspace connection {#google-workspace}

Paste the whole JSON key of a Google Cloud service account that has no IAM
roles. A Google Workspace super admin authorizes its client ID for
domain-wide delegation with the scope `https://mail.google.com/`, and turns
on the SMTP relay service for this server's public IP address. Google can
take up to 24 hours to apply either change.

Keep the key's downloaded file until setup has finished. Starting setup
again asks for the key, and Google can't download the same one twice. Then
delete the file and any other copies.

The ParishKit README's
[Google Cloud and Google Workspace](https://github.com/epiphany40223/parishkit#google-cloud-and-google-workspace)
section walks through the service account, and the
[Stewardship Google setup guide](https://github.com/epiphany40223/parishkit/blob/main/docs/guides/stewardship-google-setup.md)
gives the relay's steps. This step needs Outgoing email settings and the
Testing recipient saved first.

## Test email {#mail-test}

**Send an explicit test** sends one fixed, fictional email to the Testing
recipient. Setup can finish only once Google accepts a test of the current
settings, so send a new one after changing Outgoing email settings, the
Testing recipient or the Google Workspace key.

Google accepting it doesn't prove it arrived: check that inbox. A test with
no result is never sent again by itself. The page updates itself while a
test is on its way. Once Google accepts one, the step's button continues to
the next step.

If a test fails because Google hasn't applied a change yet, this setup may
end before it does. That is fine: if it has ended, start a new setup
tomorrow and enter the settings and the key again.

## Slack notifications (optional) {#slack}

Slack can carry alerts about problems that need an Administrator. Tick
**Enable Slack notifications**, then enter the **Slack channel ID** (not its
name) and your Slack app's bot token, which starts with `xoxb-`. The app
needs the `chat:write` permission and must be invited to the channel.

Without Slack, leave the box unticked and choose **Continue without Slack
for now**: setup can finish only once you have chosen.

A token is saved with its channel, so a new channel ID needs the token
again. This step checks only that the token looks like a bot token, and
sends nothing. Turning Slack off discards the token.

## Test Slack {#slack-test}

Only while Slack is on. **Send an explicit test** posts one fixed test
message to the channel, with no parishioner data. Setup can finish only once
a test of the current settings succeeds. A test with no result is never sent
again by itself. Once one succeeds, the step's button continues to the next
step.

## Parish logos {#branding}

Upload the parish logo: a PNG, JPEG or WebP image of up to 5 MB, best on a
plain or transparent background. Family pages show it in their header and
as the browser tab's icon, so Families know the site is the parish's. Until
setup finishes, only this sign-in sees it.

Setup needs a picture here. Without a logo at hand, another still picture
will do for now: a PNG, JPEG or WebP of at least 256 pixels on its longer
side, up to 16 megapixels and 5 MB. An Administrator can replace it later on
the Parish logos page.

## Administrative access {#access}

List who else may sign in, one email address per line, as Staff, Ministry
leaders or Administrators. Each address becomes one user with the highest
role it is listed under, and nobody else gets in: access is by address,
never by a whole domain. The sign-in that runs setup keeps its
Administrator access.

Staff see every Family's contact details and answers and review every
Ministry's requests, but cannot change settings. A Family's pledge needs its own
right, given on Users. Invisible characters pasted with an address are taken
out.

Everyone signs in with a Google Account for their address. A Ministry leader
sees only the Ministries where they hold one of the ParishSoft Ministry
roles listed in Campaign settings. The lists take effect when setup
finishes. After that, the Users page adds people, names them and changes
their roles.

## ParishSoft connection {#parishsoft}

ParishSoft holds the parish's Families, Members, Ministries and giving.
Paste the API key ParishSoft issued to the parish; ParishSoft support can
give you one.

Once the key is saved, the system asks ParishSoft which organizations the
key reaches, usually in a few seconds. Confirm the parish's own, or choose
it from the list. Only that organization's data is ever loaded, and the
choice can't be changed after setup.

An organization with no Families can't be chosen. Setup only reads from
ParishSoft. If ParishSoft can't be reached, the saved key is kept, and
**Try again** asks again.

## Check parish data {#source}

The check starts by itself and usually takes a few seconds. It asks
ParishSoft for the organization's name and how many Families and Members it
holds. It reads no Family's or Member's details, and changes nothing in
ParishSoft. A different key or organization needs a new check.

The parish data itself is loaded when setup finishes, which takes several
minutes, about ten for a parish of a few thousand Families.

## Off-site backups (optional) {#backup}

The server makes an encrypted backup every night. A copy kept elsewhere
protects the parish if the server is lost or damaged. Tick **Copy each
backup to Google Drive** to copy each one to a Drive folder through the
Google Workspace connection, or turn them on later from Off-site backups
(Google Drive) in Integrations.

Every backup is encrypted to the backup encryption key the server operator
installed. Only its private key, which the parish keeps away from this
server, can open them: without it no backup can be restored. The system
never holds the private key, and can't show or send it. After setup, an
Administrator can replace the key from Integrations.

## Finish setup {#finish}

**Check readiness and finish setup** first checks that everything is ready,
including accepted tests of these exact settings. Then it locks the
settings, saves the keys, loads the parish data from ParishSoft and makes
it all the system's configuration.

Loading the parish data takes several minutes, about ten for a parish of a
few thousand Families. The system stays in Testing mode, so no Family
receives anything until you go live.

Stay signed in: only this sign-in can watch or cancel setup from here, and
its time limits still apply. You can cancel until setup completes, but
can't change the locked settings.

## Finishing setup {#finishing}

The page updates itself while the server installs the keys, applies the
configuration and loads the parish data. The worker and mail services pick
up the new keys by themselves. Only if that takes longer than expected does
the page ask for whoever manages the server, whose steps are in the
[operator guide](https://github.com/epiphany40223/parishkit/blob/main/docs/guides/stewardship-runtime.md#first-database-and-application-startup).
This site can't restart containers.

If a step fails, its box gives a short reason, and **What happened and what
to do**, below the steps, explains it. If it was the final parish data load,
**Load again** there runs it again when it can. **Cancel initial setup** ends the
attempt for good and keeps your Administrator access; it can't undo a
completed setup.

After a cancel, background cleanup restores the original configuration
before a new attempt can finish. If whoever manages the server recreated the
worker and mail containers by hand during this setup, for a key file at its
own path, they recreate them again after cleanup, as the operator guide
says.

## After setup {#after}

Alerts come from this site, so they stop when it does. Have an outside
monitoring service, such as UptimeRobot, open the site's /status address and
alert you when the answer isn't status 200.
[How do I hear that the site itself has stopped?](help:questions-for-it-staff#outside-monitor)
says what to enter.
