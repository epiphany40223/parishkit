---
title: Integrations
audience: it
group: page
summary: Change the Google Workspace mail, outgoing address and Slack settings, and replace their keys.
pages: [integrations, integration_settings/google_workspace, integration_settings/email, integration_settings/slack]
roles: [administrator]
phase: any
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/setup-mail.html
---

[Integrations](page:integrations) lists the outside services this system
connects to: ParishSoft for parish data, Google Workspace for email, Slack for
alerts and Google Drive for off-site backups, with each one's state. Select
one that is set up to open its page, which shows the settings in use now and
where you change them or replace its key.

A Status of Needs attention means something is wrong with the integration:
the link beside it opens the page that says what. For Slack it means the
[newest alert failed](help:system-health#slack-alert), and it stays until a
later one arrives or you change the channel or the bot token.

Not used yet means no backup has used the folder or key as it is now set.
Status unavailable means the system could not check just now.

ParishSoft has [its own topic](help:connect-parishsoft), and so do
[off-site backups](help:off-site-backups) and the [backup encryption
key](help:backup-encryption-key).

## Change settings or a key {#change}

Choose **Save**, check the changes, then choose **Apply**. A new key is
checked with its service first, then switched to automatically. Settings
saved with a key wait for that check too, even if you paste the current key
again. If the check fails, the current key and settings stay in use.

The check doesn't prove that email or Slack alerts arrive. To check email,
send a test from Preview and test email ([Pages and
emails](help:pages-and-emails#test) says how). Slack has no test here: the
next alert shows whether alerts arrive, and [System
health](help:system-health#slack-alert) says so if it fails.

If the page says in red that switching to a new key did not finish, choose
**Finish switching to the new key** at once: the integration stops until you
do. The confirmation lists any other setting that changes too.

If the page says in red that a key change did not finish and is not undone yet,
ask the server operator to check that integration's key installer. If it also
says that email or alerts are stopped, ask at once.

You can change other settings meanwhile. Reload the page to check, and save the
key again once it says that the change was undone.

If a message says that the page changed in another tab or session, reload it and
paste the key again. For a new key even a user added meanwhile counts; for other
settings that doesn't matter.

## Google Workspace mail {#workspace}

**Delegated mailbox** is a licensed Workspace user, not the service account.
The service account acts as it through domain-wide delegation (scope
`https://mail.google.com/`) and sends through the Google Workspace SMTP relay,
which must allow that mailbox and this server's public IP address. **New
service-account key (JSON)** takes the whole key file.

## Outgoing email addresses {#addresses}

**From address** is the delegated mailbox or a verified “Send mail as” alias.
**From name** defaults to the Parish name. **Reply-to address** should be one
someone reads, such as the parish office. Let only people who may see Family codes
read either mailbox: replies and "delivery failed" messages often quote a Family's code
and link.

Families' pages and emails also give the Reply-to address as the parish's email
address (Parish email where you edit them), so a new one changes there too. An
address you typed yourself in a page or email stays as it is.

## Try a changed address {#try-address}

An address changed without pasting a key isn't checked. A changed **Delegated
mailbox**, **From address** or **Reply-to address** is used for the next email
sent. While going live, leave them and the **From name** alone, or Confirm
Production refuses, as the review says before you choose Apply: see [Confirm
Production](help:go-live#confirm).

If the old mailbox has stopped working, apply the change at once. If sending
has halted, then choose **Clear the halt** on [System
health](page:system_health): it signs in to the new mailbox first.

Otherwise, once there is a campaign, send a test with the change:

1. If the campaign is live, first pause its email on [Pause and resume
   mail](page:delivery_control). A test can't be sent while live email is
   going out.
2. Apply the change, then [send yourself a
   test](help:pages-and-emails#test). If the campaign is live, see [Send a test
   once the campaign is live](help:pages-and-emails#sample) instead.
3. When it arrives, check that it comes from the right From address. Reply to
   it, and check that your reply reaches the Reply-to address.
4. If you paused live email, [resume it](help:pause-and-resume-mail#resume)
   within 30 minutes of the test, or the page may ask for another. After the
   campaign closes, [resolve the held
   messages](help:pause-and-resume-mail#closed) instead.

## Slack notifications {#slack}

Alerts that need an Administrator go to one Slack channel. Enter its **Slack
channel ID**, not its name (a webhook URL doesn't work), invite the app's bot
to it, and paste the bot token, which starts with `xoxb-`. Once Slack is set
up, **Remove Slack** stops the alerts.

Most alerts end with a link to the page to open. Others in the channel see your
site's address, but the page opens only after signing in.

## Related {#related}

- [Before the campaign: set up the system](help:before-the-campaign#set-up)
- [Connect ParishSoft](help:connect-parishsoft)
- [Off-site backups](help:off-site-backups)
- [Backup encryption key](help:backup-encryption-key)
