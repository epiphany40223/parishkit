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

[Integrations](page:integrations) lists the outside services, each with the
settings in use now. ParishSoft has [its own topic](help:connect-parishsoft),
and so do [off-site backups](help:off-site-backups) and the [backup encryption
key](help:backup-encryption-key).

## Change settings or a key {#change}

Choose **Save**, check the changes, then choose **Apply**. A new key is
checked with its service first, then used; if the check fails, the current key
stays.

The check doesn't prove that email or Slack alerts arrive, so send a test
afterwards. If the page says in red that switching to a new key did not
finish, choose **Finish switching to the new key** at once: the integration
stops until you do.

## Google Workspace mail {#workspace}

**Delegated mailbox** is a licensed Workspace user, not the service account.
The service account acts as it through domain-wide delegation (scope
`https://mail.google.com/`) and sends through the Google Workspace SMTP relay,
which must allow that mailbox and this server's public IP address. **New
service-account key (JSON)** takes the whole key file.

## Outgoing email addresses {#addresses}

**From address** is the delegated mailbox or a verified “Send mail as” alias.
**From name** defaults to the Parish name. **Reply-to address** should be one
someone reads, such as the parish office.

## Slack notifications {#slack}

Alerts that need an Administrator go to one Slack channel. Enter its **Slack
channel ID**, not its name (a webhook URL doesn't work), invite the app's bot
to it, and paste the bot token, which starts with `xoxb-`. Once Slack is set
up, **Remove Slack** stops the alerts.
