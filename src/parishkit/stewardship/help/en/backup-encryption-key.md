---
title: Backup encryption key
audience: it
group: page
summary: Check the public key that seals every backup, and replace it with a key pair made off this server.
pages: [integration_settings/backup_key]
roles: [administrator]
phase: any
covers:
  - src/parishkit/stewardship/accounts/templates/stewardship/backup-key.html
  - src/parishkit/stewardship/accounts/templates/stewardship/components/key-computer.html
  - src/parishkit/stewardship/accounts/templates/stewardship/components/copy-command.html
---

Backups are encrypted with the parish's public key; only its private key, kept
off this server, opens them. **Key in use** shows the fingerprint once known:
compare it with your private key's.

To replace it, make a key pair on your computer (OpenSSL 3.5 or newer) with
the page's commands, paste the **New public key**, choose **Continue**, prove
you hold the private key with openssl's code, and apply.

Keep each private key in two safe places off this server and out of
cloud-synced folders, and give a copy to a second trusted person.

After the next backup, open it with the new private key; while this page asks,
confirm that here to end the key-change alert. Keep old private keys about a
year, until their backups are deleted.
