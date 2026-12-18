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

Every backup is encrypted with the parish's public key before it is written;
only the matching private key, which the parish keeps on its own computer,
away from this server, opens it. **Key in use** shows the fingerprint once
known: compare it with your private key's.

To replace it, make a key pair on your own computer, never on this server,
with the page's commands, paste the **New public key**, choose **Continue**,
prove you hold the private key with openssl's code, and apply.

## Which openssl {#openssl}

The page's commands use the standard `openssl` command, version 3.5 or
newer. On a Mac, that is Homebrew's: the one built into macOS can't make this
kind of key. On Windows, it is the one Git for Windows adds, run in Git Bash.
On Linux, it is the system's, if it is new enough.

## Keep the private key {#keep}

Keep each private key in two safe places off this server and out of
cloud-synced folders, and give a copy to a second trusted person.

After the next backup, open it with the new private key; while this page asks,
confirm that here to end the key-change alert. Keep old private keys about a
year, until their backups are deleted.

## Related {#related}

- [Before the campaign: set up the system](help:before-the-campaign#set-up)
- [Off-site backups](help:off-site-backups)
- [Integrations](help:integrations)
