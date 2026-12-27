---
title: Off-site backups
audience: it
group: page
summary: Copy each encrypted backup to a Google Drive folder, so a lost server doesn't lose the backups.
pages: [integration_settings/backup]
roles: [administrator]
phase: any
---

Off-site copies put each encrypted backup in a Google Drive folder too. The
folder keeps the same backups as the server, the newest of each of the last 30
days and 12 months, and moves older ones to Drive's trash. They use Google
Workspace mail's service account and delegated mailbox, so set that up first.

Where automatic updates are set up, the server installs none until off-site
copies are set up too.

The page lists the one-time steps in Google: enable the Google Drive API, add
the Drive scope to the service account's domain-wide delegation, and make a
folder, preferably in a shared drive, with the delegated mailbox as a Content
manager.

Paste the folder's link into **Google Drive folder link**, choose **Test
access**, and once the test succeeds, **Save**, then **Apply**. Once copies
are set up, **Turn off off-site copies** stops them and leaves the copies
already in Google Drive.

## Related {#related}

- [Before the campaign: set up the system](help:before-the-campaign#set-up)
- [Backup encryption key](help:backup-encryption-key)
- [Integrations](help:integrations)
