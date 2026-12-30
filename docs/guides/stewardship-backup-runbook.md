# Stewardship backup runbook

The operator's procedure for the v1 backup: making the key, running the
nightly backup, copying it off the host, checking it, and restoring it into
a disposable environment. The [backup guide](stewardship-backup.md) explains
the design; the [deployment runbook](stewardship-deployment-runbook.md) says
when a backup is required (before Production activation and before every
upgrade). Where this runbook and the guide disagree, the guide is right.

A deployment provisioned before the release that introduced the backup has
no backup login, password, directory or record table; reinstall it from
scratch first, as the deployment runbook's Testing-mode section says.

## The key

Every backup is sealed to one ML-KEM-1024 public key (post-quantum, FIPS
203) whose private key the parish keeps on its own computer, away from the
server. The parish chooses a trusted person to make the pair (the key
maker: its IT administrator, or a technical volunteer who helps run the
system), who makes it, and proves they hold it, with the standard `openssl`
command on their own computer: never on the server, and never with the
release image. The private key is never held by one person only: the key
maker shares it with at least one other trusted holder (for example the
parish's IT administrator). The
[operations specification](../specs/stewardship/operations/spec.md#backup-encryption-key)
is the design and says why each part of each command is there; the
[backup guide](stewardship-backup.md) explains what the key protects.

Every command below is fixed text: the Admin portal's **Backup encryption
key** page and `pk-admin` give exactly the same characters, and only the
date in the folder name (`YYYY-MM-DD`, today's date) varies. Compare any
command a page shows with this runbook before you run it next to a private
key. Paste a command, read it in the terminal, then press Enter.

### The key computer's openssl

The key computer needs **OpenSSL 3.5 or newer**, the first release with
ML-KEM. An older build stops with an error; it never makes another kind of
key. (The server's own `openssl` never needs ML-KEM: `backup-key-check` and
`backup-open` run in the release image.)

- **Mac:** Homebrew's OpenSSL. The `openssl` built into macOS (LibreSSL)
  cannot make this key, so every Mac command names Homebrew's as
  `"$(brew --prefix openssl)/bin/openssl"`. The **Mac form** of a command
  differs from the other form in that alone, and is the same on Apple
  silicon and Intel Macs.
- **Windows:** Git Bash, from Git for Windows 2.51.0(2) or newer. This route
  is not tested on Windows yet
  ([#2595](https://github.com/epiphany40223/parishkit/issues/2595)). Paste
  in Git Bash with Shift+Insert, since Ctrl+V does not paste. Command Prompt
  and PowerShell are not supported.
- **Linux:** a release whose `openssl` is 3.5 or newer, such as Debian 13,
  Ubuntu 26.04 or Fedora 43. Ubuntu 24.04 (OpenSSL 3.0), also under WSL on
  Windows, cannot make this key.

Check the version first, before any key is made. On Linux or Windows:

```sh
openssl version
```

On a Mac:

```sh
"$(brew --prefix openssl)/bin/openssl" version
```

It must print `OpenSSL 3.5` or later (`OpenSSL 4` is fine). Otherwise:

- **Mac:** `command not found` for `brew` means Homebrew is missing: install
  it from brew.sh, run the Next steps its installer prints, open a new
  Terminal window, then run `brew install openssl`. Only `No such file or
  directory` means Homebrew's OpenSSL is missing: `brew install openssl`. An
  older version: `brew update`, then `brew install openssl`, which upgrades
  it.
- **Windows:** install the current Git for Windows from git-scm.com and open
  a new Git Bash window.
- **Linux:** use a newer release, or another computer.

Then run the version command again.

### Making the pair

In a terminal on the key maker's own computer (on Windows, Git Bash), run
**one** of the commands below, never two, in one window. Each starts with a
bare `cd`, so the key folder is always made in your home folder, which must
not be synced to a cloud service (iCloud Drive's Desktop and Documents,
OneDrive, Dropbox, Google Drive).

Without a passphrase (the usual choice), on Linux or Windows:

```sh
cd && (umask 077 && mkdir stewardship-backup-key-YYYY-MM-DD) && cd stewardship-backup-key-YYYY-MM-DD && (umask 077 && set -C && openssl genpkey -algorithm ML-KEM-1024 -provparam ml-kem.output_formats=seed-only > stewardship-backup.key) && openssl pkey -in stewardship-backup.key -pubout -out stewardship-backup.pub
```

Without a passphrase, on a Mac:

```sh
cd && (umask 077 && mkdir stewardship-backup-key-YYYY-MM-DD) && cd stewardship-backup-key-YYYY-MM-DD && (umask 077 && set -C && "$(brew --prefix openssl)/bin/openssl" genpkey -algorithm ML-KEM-1024 -provparam ml-kem.output_formats=seed-only > stewardship-backup.key) && "$(brew --prefix openssl)/bin/openssl" pkey -in stewardship-backup.key -pubout -out stewardship-backup.pub
```

It prints nothing when it works. It makes a folder only you can open, the
private key `stewardship-backup.key` in it (readable by you alone) and the
public key file `stewardship-backup.pub`. If it says the folder exists
(`File exists`), or `openssl` prints an error, no key was made: add `-2` to
the folder name in both places and run it again (after fixing the version,
if `openssl` failed). It never replaces a private key.

To protect the private key with a passphrase too, run one of these instead
(the key is encrypted with 600,000 PBKDF2 iterations). `openssl` asks for the
passphrase twice when it makes the key, once more when it writes the public
key file, and again each time the key is used (the proof and the manifest
key check; `backup-open` asks too). Use a long passphrase: at least five
random words or 20 random characters. A forgotten passphrase makes every
backup sealed to the key unreadable, like a lost key, so keep it with the
parish's recovery records, never in the key folder. The default is no
passphrase, and on Windows make the key without one: whether `openssl` can
ask for it in Git Bash is not tested
([#2595](https://github.com/epiphany40223/parishkit/issues/2595)).

With a passphrase, on Linux:

```sh
cd && (umask 077 && mkdir stewardship-backup-key-YYYY-MM-DD) && cd stewardship-backup-key-YYYY-MM-DD && (umask 077 && set -C && openssl genpkey -algorithm ML-KEM-1024 -provparam ml-kem.output_formats=seed-only | openssl pkcs8 -topk8 -v2 aes-256-cbc -iter 600000 -provparam ml-kem.output_formats=seed-only > stewardship-backup.key) && openssl pkey -in stewardship-backup.key -pubout -out stewardship-backup.pub
```

With a passphrase, on a Mac:

```sh
cd && (umask 077 && mkdir stewardship-backup-key-YYYY-MM-DD) && cd stewardship-backup-key-YYYY-MM-DD && (umask 077 && set -C && "$(brew --prefix openssl)/bin/openssl" genpkey -algorithm ML-KEM-1024 -provparam ml-kem.output_formats=seed-only | "$(brew --prefix openssl)/bin/openssl" pkcs8 -topk8 -v2 aes-256-cbc -iter 600000 -provparam ml-kem.output_formats=seed-only > stewardship-backup.key) && "$(brew --prefix openssl)/bin/openssl" pkey -in stewardship-backup.key -pubout -out stewardship-backup.pub
```

In a new window (the first one was closed), go back into the key folder
before any later command, with the date the folder was made and any `-2`
you added:

```sh
cd ~/stewardship-backup-key-YYYY-MM-DD
```

Check that the private key is in the form `backup-open` reads. This command
reads only its size:

```sh
wc -c stewardship-backup.key
```

It must print `172` (`347` with a passphrase) before the file name. Any
other number means this key cannot be used: make a new pair with `-2` added
to the folder name in both places.

Show the key's fingerprint (16 hexadecimal digits, its only name) and write
it down with the private key and each of its copies. On Linux or Windows:

```sh
openssl pkey -pubin -in stewardship-backup.pub -outform DER | openssl dgst -sha256 -r | cut -c1-16
```

On a Mac:

```sh
"$(brew --prefix openssl)/bin/openssl" pkey -pubin -in stewardship-backup.pub -outform DER | "$(brew --prefix openssl)/bin/openssl" dgst -sha256 -r | cut -c1-16
```

Then show the public key, 36 lines (2,206 bytes) from `-----BEGIN PUBLIC
KEY-----` to `-----END PUBLIC KEY-----`:

```sh
cat stewardship-backup.pub
```

**Keep the key.** Keep `stewardship-backup.key` where the parish keeps its
other recovery material, with a copy in a second place, both away from the
server and out of any cloud-synced folder, and give a copy, with its
fingerprint, to at least one other trusted holder, so the key is never held
by one person only. Run the `wc -c` check above on each kept copy (in its
folder); each must print the same size. Whoever holds the key can read
every backup, and without it no backup can be read. Never paste it into any
web page. The public key file is not secret.

**A fingerprint where `openssl` is older.** A computer with only OpenSSL 3.0
to 3.4 or LibreSSL, such as a server running Ubuntu 24.04, cannot read the
key, but prints the same fingerprint from the public key file's own lines,
which are the same bytes in base64:

```sh
sed '/^-----/d' stewardship-backup.pub | openssl base64 -d | openssl dgst -sha256 -r | cut -c1-16
```

It does not check that the file is a key; `backup-key-check` (below) does.

### Installing the public key

At the first installation the operator installs the public key as the
`backup_data` credential: copy `stewardship-backup.pub` to the host as it
is, check it with the release image, and install it at
`credentials/backup_data/credential` under the runtime root, owned by
UID/GID `10001:10001` in a `0700` directory with mode `0600`, as every
credential file is (the
[deployment runbook](stewardship-deployment-runbook.md#first-installation)
gives the whole step). The same steps apply to a running deployment whose
file is missing or damaged. The check admits only a backup public key (the
operations specification's
[admitted public keys](../specs/stewardship/operations/spec.md#admitted-public-keys))
and prints its fingerprint, which must be the one the key maker
recorded:

```text
docker run --rm --network none --user "$(id -u):$(id -g)" --read-only \
  --cap-drop ALL --security-opt no-new-privileges:true \
  --mount type=bind,source=PUBLIC_KEY_DIRECTORY,target=/key,readonly \
  IMAGE backup-key-check --public-key /key/stewardship-backup.pub
```

Run it as the login that owns the file, not in a root shell: without its
capabilities, root can't read a file that only another login may read. If that
login may not use Docker, put `sudo` before `docker`; the check still runs
under the login's own number.

It prints `{"recipient_fingerprint": "..."}` and exits 0, or prints why the
file is not a backup public key and exits 2. Every rendered
`config/services/backup-worker.yaml` names the file the backup reads
(`jq -er '.deployment.secrets.backup_data' RUNTIME_ROOT/config/services/backup-worker.yaml`).

A backup that finds no usable key there (a missing file, a one-line X25519
key, a key of another algorithm, a damaged file) refuses before it writes
anything, prints
`ERROR: backup refused: the backup encryption key is missing or in the old
format; install a new key as the backup runbook describes under "Installing
the public key"` and,
where the database allows it, records a CRITICAL `backup_key_unusable`
entry, which opens an incident at once and shows on System health's
Backups tile. Both end with the next backup that finishes.

Every backup prints the `recipient_fingerprint` of the public key it sealed
to; after the first one, confirm it equals the fingerprint recorded with
the key. A mismatch means the kept private key is not the installed public
key's pair: every backup would still succeed and none could be opened. A
backup whose key differs from the previous run's (the `backup_data` file was
replaced) still runs, prints `"recipient_changed": true` and logs a WARNING
`configuration_digest_mismatch` line whose `failure_kind` is
`backup_recipient_changed`. The scheduler then raises the
`backup_key_changed` operational incident (CRITICAL) through the configured
alert routes (when an Administrator applied that key on the portal's
**Backup encryption key** page before the backup completed, it opens as a
WARNING and is routed once it escalates, about 15 minutes later; see
[Replacing the key](#replacing-the-key)), and writes one System log entry
(`configuration_digest_mismatch`, outcome `changed`) that says in plain
words what happened; the entry cannot name the fingerprints, so compare
each backup's printed `recipient_fingerprint` (or its row in
`stewardship_backup_run`) with the one recorded with the key. The incident
stays open for two days after the backup that changed the key, even if
later backups use the new key, and then resolves by itself: resolving means
only that no backup in the last two days changed the key, not that anyone
confirmed the kept key opens them. It ends earlier once an Administrator
confirms the proof on the portal's **Backup encryption key** page (below).
The change is announced once: the incident's alert is sent when it opens (or escalates)
and never repeats, and its end sends no "resolved" alert (#2637). Unless
you installed a new key on purpose, find out why; either way, open the new
set with each kept copy of the private key, as the restore drill does. The
fingerprint names the installed public key, so on its own it proves nothing
about the private key you kept. The
[restore drill](#restore-drill) is the proof: `backup-open` opens a set only
with the matching private key and then prints its `recipient_fingerprint`,
so the drill records that each kept copy of the private key opened the set.

### Replacing the key

An Administrator can replace the public key new backups are sealed to from
the Admin portal: **Integrations → Backup encryption key**. The page shows
the fingerprint of the key in use; before a key is set there, that is the
key the newest backup used from the installed `backup_data` file. The
private key never goes to the server, and the page refuses to continue until
the Administrator proves they hold it, on the computer that holds the new
key folder: the commands read the challenge the browser copies, so a key
maker who is not an Administrator does this with one. The page gives the
same commands as this runbook, each with a **Copy command** button that
copies it without a line ending:

1. On the key maker's own computer, check `openssl`'s version, then make a
   new pair as in [Making the pair](#making-the-pair), in a new dated
   folder, with the key form check; record its fingerprint with it, and
   give a copy to a second trusted holder.
2. Paste the whole public key, every line `cat stewardship-backup.pub`
   prints from `-----BEGIN PUBLIC KEY-----` to `-----END PUBLIC KEY-----`
   and nothing before or after, in **New public key** and select
   **Continue**. The page refuses a private key in the browser, before
   anything is sent, at the field, with **Clear the field** to empty it. It
   shows the new fingerprint, which must be the one you recorded, and a
   challenge: a secret locked with the new public key, one line of 2,092
   characters, captioned "Challenge (copy only)". The challenge works for
   15 minutes.
3. In a terminal in the key folder (in a new window, first the `cd`
   command above, with the date and any `-2` of the folder you made),
   paste the [proof command](#the-proof-commands) for your computer, but
   do not press Enter yet. On Linux, or anywhere the clipboard command does
   not work: copy the challenge, paste it into a text editor as one line
   and save it as plain text named `challenge.txt` in the key folder (in
   TextEdit on a Mac, first Format > Make Plain Text), then run the file
   command and go on at step 5.
4. Copy the challenge with its own **Copy challenge** (which replaces the
   command on the clipboard), and do not paste it anywhere, then press
   Enter in the terminal: the waiting command reads the challenge from the
   clipboard. `openssl` asks for the passphrase if the key has one. The
   command prints a code of 16 hexadecimal digits, like
   `3f9a0c27b1d45e88`. The challenge is never part of a command: the shell
   never reads it. If it prints an error or `command not found` before the
   code, the usual causes are: Enter was pressed before the challenge was
   copied; the challenge was pasted into the terminal; the command is for
   another kind of computer; the terminal is not in the new key folder; or
   the passphrase was wrong. Press Ctrl+C and do steps 3 and 4 again. The
   code `b8d98e8c7a91e8a1` always means `openssl` failed: it is the code of
   nothing, and the error is printed above it.
5. Paste the code in **Code from openssl** and select **Check code and
   continue** (a code works for 15 minutes after **Continue**). A code that
   does not match means the private key is not the pair of the pasted
   public key (`openssl` prints no error for a wrong key), or that the
   challenge changed while it was copied: check the folder and copy the
   challenge again, or choose **Start over**. Check the old and new
   fingerprints in the dialog and select **Apply**. The change is applied
   like any other settings change.

#### The proof commands

On a Mac, from the clipboard:

```sh
pbpaste | "$(brew --prefix openssl)/bin/openssl" base64 -d -A | "$(brew --prefix openssl)/bin/openssl" pkeyutl -decap -inkey stewardship-backup.key | "$(brew --prefix openssl)/bin/openssl" dgst -sha384 -hmac pk-stewardship-backup-key-code-v3 -r | cut -c1-16
```

On a Mac, from `challenge.txt` in the key folder:

```sh
"$(brew --prefix openssl)/bin/openssl" base64 -d -A -in challenge.txt | "$(brew --prefix openssl)/bin/openssl" pkeyutl -decap -inkey stewardship-backup.key | "$(brew --prefix openssl)/bin/openssl" dgst -sha384 -hmac pk-stewardship-backup-key-code-v3 -r | cut -c1-16
```

On Windows, in Git Bash (paste with Shift+Insert), from the clipboard:

```sh
cat /dev/clipboard | openssl base64 -d -A | openssl pkeyutl -decap -inkey stewardship-backup.key | openssl dgst -sha384 -hmac pk-stewardship-backup-key-code-v3 -r | cut -c1-16
```

On Linux, or on Windows in Git Bash, from `challenge.txt` in the key folder:

```sh
openssl base64 -d -A -in challenge.txt | openssl pkeyutl -decap -inkey stewardship-backup.key | openssl dgst -sha384 -hmac pk-stewardship-backup-key-code-v3 -r | cut -c1-16
```

#### With pk-admin

The page's three steps are its own forms, posted with `pk-admin post`
from a full-scope session: the public key file through `--secret
public_key=PATH` gives the same challenge (in the step's `outputs`) and the
same four commands, the code goes through `--secret code=-`, and the
review's Apply needs `--yes`
([Admin automation guide](stewardship-admin-automation.md#replacing-the-backup-encryption-key)).
First make the copy root's and private, `chown root:root stewardship-backup.pub`
and `chmod 600 stewardship-backup.pub`: `openssl` writes the file readable by everyone (mode 644), and `pk-admin` reads it as it
reads a secret, refusing a file that a group or other users can read or
write.

#### After the change

The next backup seals to the new key and prints `"recipient_source":
"configured"`; the `backup_data` file is no longer used, and the key cannot
be removed from the portal, only replaced. Applying it sends every
Administrator of the last 30 days a "Backup encryption key replaced"
security alert naming who changed it, when, and the key IDs before and
after; it stays on the Admin home page until an Administrator other than
the one who made it acknowledges it. The next backup opens the
`backup_key_changed` incident as a WARNING, which escalates to CRITICAL
and is routed about 15 minutes later like any other; a different key
appearing any other way is CRITICAL at once. Either way the change is
announced once: no repeats while the incident stays open, and no
"resolved" alert when it ends. If nobody at the
parish planned the change, replace the key again with the parish's own key
and find out who made it. Open that backup with the
new private key, as in [Checking the kept keys](#checking-the-kept-keys).
Once every kept copy has opened it, an Administrator selects **I opened the
newest backup with the kept private key** on the **Backup encryption key**
page (or, from a full-scope session, runs `pk-admin post
integration_settings --arg target=backup_key --form backup-key-opened`,
the same button, and checks that its status notice starts "Recorded:"),
and the incident ends at the next check,
within a few minutes. That covers every key change up to the newest backup,
including an unplanned key replaced since, because the key in use now opens
with the kept key. A later change to any key opens it again.

Keep every old private key, and its copies, until every set sealed to it
has left retention on the host and in Google Drive (the monthly sets keep
it up to about a year). A set names the fingerprint of the key it needs in
its manifest; a lost private key makes its sets unreadable. If a private
key may have been exposed (for example it was pasted into a web page),
replace the key at once; the sets already sealed to it stay readable to
whoever has it until they leave retention.

Keep beside the private key, off the host, everything a restore onto a new
host needs that no backup set holds: the deployment YAML, the deployment
UUID, the Compose project name, the runtime root path and each release's
image digest. The
[deployment runbook](stewardship-deployment-runbook.md#first-installation)
records them in the operators' notes; a copy of those notes that exists only
on the host is lost with it.

### The switch from the X25519 key

The one deployment installed before the openssl key switched to it once,
in an attended upgrade to `stewardship-v1.37.0` (2026-12-04), after which
every set sealed to the X25519 key was to be deleted and the X25519
private key destroyed (the operations specification's
[one-time switch](../specs/stewardship/operations/spec.md#backup-encryption-key)).
Its steps, including that deletion checklist, are in
[this runbook as of that release](https://github.com/epiphany40223/parishkit/blob/stewardship-v1.37.0/docs/guides/stewardship-backup-runbook.md#switching-to-the-openssl-key).
No other deployment needs them: every installation since starts with the
openssl key, as [Installing the public key](#installing-the-public-key)
says.

## The nightly backup

Run the rendered `backup-worker` profile with the same Compose file and
project name the deployment uses:

```text
docker compose ... run --rm backup-worker
```

It prints one JSON line naming the sizes, the recipient fingerprint (and
whether it changed since the previous run) and the manifest digest and
exits `0`; on any refusal it prints one generic line and
exits `2`, and the process log records only reviewed values: a
`startup_rejected` line whose `failure_kind` is the category (a
configuration refusal, for most causes). When the database dump itself
failed or produced nothing, a `startup_rejected` line with
`backup_dump_failed` comes first, followed by the command's general
configuration refusal. `pg_dump`'s own text is never logged, since it can
name hosts, roles and paths. A dump still running after two hours is
stopped: a `task_timed_out` line naming `backup_dump`, the limit and the
elapsed time comes before the `backup_dump_failed` line, and the run exits
`2`. The same facts are kept as a `task_timed_out` entry in Admin's System
logs (#2889), written best effort: keep the cron job's output, as below,
for the case where the database could not take that entry too; the overdue
alert also reports the missed backup. Keep the printed
manifest digest off the host: the sealed files prove that they were not
altered, not who made them, and the digest is how a restore proves it is
restoring the set the deployment recorded. The database records it too
(`stewardship_backup_run`), but only on the host, and no set holds its own
row. When the sets go off the host by `rsync` or `rclone`, the cron job can
append the line to a log that goes with them. The Google Drive copy below
sends only the set, so with it, send the line off the host yourself: for
example, have cron mail the command's output to the operators, or append it
to a file that another off-host copy picks up. Schedule it
from the host's cron twice a day, twelve hours apart by the host's own
clock and not between midnight and 4:00, when clocks change (for example at
11:17 and 23:17). Also back up once immediately before Production activation
and before every upgrade: an Administrator chooses **Take a backup now** on
System health, or you run the command by hand. `CRON_TZ` has no effect in Ubuntu's default cron. The
overdue alert below fires after 24 hours without a completed backup, so a
single nightly run would page on any late night. Where the clock changes
for summer time, one gap a year is 11 hours and one is 13, well within that.

A setting or key saved while a backup runs makes it start again, dump
included, at most twice and within the same two hours. Each time an INFO
`task_failed` line says `backup_restarted_config_changed` or
`backup_restarted_credentials_changed`, and nothing needs doing. If the
files still change after that, the run exits `2` with
`filesystem_unavailable`: run it again once the change is finished. A backup
also waits up to 30 seconds for a setting that is just being saved. On a
site where a save was interrupted, or whose initial setup is not finished,
it waits that long and then backs the site up as it is. Restoring a set made
while a save was interrupted can need
[a repair](#when-the-settings-file-and-the-database-disagree).

Also schedule **request mode** every five minutes, so an Administrator's
**Take a backup now** on the System health page runs soon after it is asked
for:

```text
*/5 * * * * docker compose ... run --rm backup-worker backup --request --config SERVICE_CONFIG
```

`SERVICE_CONFIG` is the `backup-worker` service configuration the Compose
file already passes to the profile. With no request waiting it exits `0` at
once and prints nothing, so it needs no log of its own. It also exits
quietly when the database cannot be read, when another backup is running,
when offline work (an upgrade, a migration, a restore) holds the startup
interlock, while an upgrade holds the upgrade lock (below), and during a
bulk Family email send, when the request waits for the send, or the
upgrade, to finish. When it runs a backup, it prints the same JSON line as
the scheduled run plus `request_id`, so send its output off the host the
same way. A request it never picks up lapses after 30 minutes and is never
run late: the page then says the server did not pick it up and links this
section. Every backup run, scheduled or requested, holds one backup lock
while it makes its set, so two never make sets at the same time (the
off-site uploader copies the set on its own schedule): a scheduled run waits
for a running one for at most 30 minutes, then records a `task_timed_out`
entry (`lock_timeout`) and exits `2`. A scheduled run also completes a
request that is waiting. Both request mode and scheduled runs record
requests they expired or found stuck as `task_timed_out` entries
(`lease`), with the limit, the oldest one's age and how many. During a
restore review no request is claimed; a scheduled run still backs up.

No backup starts during an upgrade
([#3622](https://github.com/epiphany40223/parishkit/issues/3622)): from
just after its own step-1 backup to the end of its run, the upgrade's host
half holds the *upgrade lock*, a lock on the deployment's configuration
directory, and every backup takes that lock, without waiting, before
anything else. A scheduled run that finds it held exits `0`, prints
nothing and records an INFO `task_failed` entry (`backup_skipped_upgrade`)
in the process log: the upgrade's own backup, made at its start, stands
in for it, and the next scheduled run backs up as usual. Request mode
exits quietly, as above, and since an upgrade usually outlasts a
request's 30 minutes, a request made during one usually lapses. A backup
that began during the upgrade's own is waited for, within the step-1
copy's limit; one that outlasts it abandons the upgrade before web stops.
A backup run that cannot open the configuration directory refuses (exit
`2`) rather than take the lock as free. The
[operations specification](../specs/stewardship/operations/spec.md#backup)
holds the rule.

Request mode arrived with the release that added Take a backup now. Its
upgrade is a schema and grant change: run the
[scripted upgrade](stewardship-deployment-runbook.md#scripted-upgrade) with
`STEWARDSHIP_SCHEMA_CHANGE=1`, so step 4 runs the migration and then
`database-grants` (the deployment runbook's
[Take a backup now](stewardship-deployment-runbook.md#take-a-backup-now-530)
section lists the steps), and install the request-mode cron line above only
after that upgrade; until the grants are applied, request mode logs one
`startup_rejected` line per poll. Before any deploy, check that no backup is running, scheduled or
requested (`docker ps --filter name=backup-worker` lists none), as for a
restore. A rollback to a release before it must also remove the
request-mode cron line, since that release has no `--request` option.

Each run leaves a dated directory under
`backups/` in the runtime root with `database.pgdump.sealed`,
`files.tar.sealed` and `manifest.json`; the sets kept are those the
[retention](#retention) rules below name. A failed run leaves its directory
without a manifest; it never counts toward retention, and a later run
removes it as that run starts (see [retention](#retention)).

### Retention

Each run, after recording its set, removes the complete sets on the host
that these rules do not keep, and the
[off-site copy](#off-site-copies-to-google-drive) applies the same rules to
its set folders. A set's date is its name: the run's start time in UTC. The
rules look only at dates, never at why a set was taken, since a scheduled,
pre-upgrade and manual backup are the same kind of set. Kept are:

- every set from the last seven days, so a day of deploys or manual runs
  does not push out the scheduled sets at once;
- the newest set of each of the last 30 UTC days, today included;
- the newest set of each of the last 12 UTC months, this month included;
- the newest fourteen sets, however old.

These are the operations specification's
[30 daily and 12 monthly](../specs/stewardship/operations/spec.md) defaults,
plus the seven-day window and the fourteen-set floor. The daily and monthly
sets are each day's and month's last, so once a day or month ends the set
kept for it never changes. A restore does not pin a set: stop the backup
cron before restoring, as the restore steps below say, so no run prunes
meanwhile.

The host and Drive share one clock, so a clock that jumps would thin both
at once. A run therefore prunes nothing when the newest set is more than
two days after the one before it, or when a set is dated more than an hour
after the current time. It logs a WARNING `task_failed` line whose
`failure_kind` names the check that fired:
`backup_retention_paused_gap` for the gap (the clock jumped forward, or
backups stopped for days) and `backup_retention_paused_future_set` for a
set dated after the clock. Check the host clock. After fixing a clock that
ran ahead, move the future-dated sets (their names are later than the
current UTC time) out of `backups/` on the host and out of the Drive
folder, or delete them; until then every run pauses, since a set is still
dated after the clock. Otherwise the next run prunes normally once its set
is close to the previous one, and the fourteen-set floor bounds what a
clock that stays wrong can remove.

Retention on the host also never removes a set mid-upload. It only tries
the off-site copy lock (an exclusive lock on the `backups/` directory, see
[off-site copies](#off-site-copies-to-google-drive)) and holds it while it
prunes; when an off-site copy holds it, the run prunes nothing and logs a
`task_failed` line with `failure_kind` `backup_retention_paused_copy`: INFO,
since it is routine and the next backup prunes, or WARNING once four or
more complete sets are already past the rules above (two days of skipped
prunes at two backups a day), so a stuck lock shows in the cron output
before the disk fills. Find the copy holding the lock as
[Stopping a running uploader](#stopping-a-running-uploader) says.

A run that fails or is stopped before it writes `manifest.json` leaves its
set directory behind, often with a partial `database.pgdump.sealed`
(for example a dump stopped at its two-hour limit). Nothing trusts such a
directory: restore, retention and the off-site copy read only sets with a
manifest. So each run, as it starts and while it holds the backup lock,
removes the directories earlier failed runs left
([#2704](https://github.com/epiphany40223/parishkit/issues/2704)): those
named like a set, dated before the run's own set, and holding no
`manifest.json`. It keeps the newest such directory for a day, so a run
that has just failed can still be inspected (copy out anything you want
to keep while it is the newest failed run, for at most a day). It never removes a directory
with a `manifest.json` (even a link or an unreadable one), the run's own
directory, one dated after it, a link (nor anything a link points to), or
any name that is not a set's. Each removal logs an INFO `task_failed` line
with `failure_kind` `backup_failed_set_removed`; a directory that cannot be
removed logs a WARNING `task_failed` line (`filesystem_unavailable`), is
left for the next run to try again, and does not stop the backup.

Get a copy of every set off the host, either with the application's
[off-site copies to Google Drive](#off-site-copies-to-google-drive) or with
`rsync` or `rclone` from the same cron job to the parish's own off-host
storage; the sealed files are safe to store anywhere, and the manifest holds
no secret.

## Off-site copies to Google Drive

An Administrator can turn on off-site copies from the portal: Integrations,
then **Off-site backups (Google Drive)**, or during initial setup, in its
optional **Off-site backups** step, which queues one Test access check of
the folder when setup completes. The off-site uploader's own
[cron line](#the-uploaders-cron-line) then uploads each new set's three
files (the two sealed files and `manifest.json`, never anything
unencrypted) within five minutes of its backup, into a subfolder named like
the set, inside the Drive folder the Administrator chose. Since the
[contract release](#upgrading-to-the-contract-release) the backup profile
itself has no route out and copies nothing. The uploader then moves
the subfolders [retention](#retention) does not keep to the Drive trash; it
never touches a file or folder it did not create. A subfolder from the last
seven days is never trashed. Older subfolders count only if they hold all
three files and the database records the set's copy as `uploaded` (and so
verified): the daily and monthly sets are chosen among those, so a failed
or partial copy never pushes a good one out. An older subfolder missing a
file is trashed. An older complete one with no recorded copy is left alone,
since it may be a copy that failed verification or one whose row a
restored database lacks; delete it by hand once a verified copy of that
day exists. The host and the Drive folder may therefore keep different sets
for a day whose newest set failed to copy: the host keeps that set and
Drive keeps the day's newest verified copy, so each day in the window still
has a set in each place. Only one run copies and prunes at a time: a run
that finds another still copying (the copy lock: an exclusive lock on the
`backups/` directory itself) leaves the copy to it, silently from cron or
as `busy` with `--wait-lock`; the run holding the lock looks for new sets
once more after its uploads, so a set finished meanwhile is copied in the
same run. The `smoke --target backup_drive --send` check takes the same
lock and reports `busy` while a copy is running. The expand release also
locked a file, `.offsite-copy.lock`, in `backups/`; since the contract
release nothing uses it, and a leftover one may be deleted. Each subfolder is tagged
with the deployment's identity, so two deployments pointed at the same folder
(for example a validation server and production) each keep and prune only
their own sets. Even so, give each deployment its own folder: a shared one
mixes both deployments' sets and makes a restore easier to get wrong, and a
deployment restored from another's backup (for example a validation server
seeded from a production backup) carries the same identity and so the same
tag, so the two would prune each other's sets. Set folders created before
this tagging keep the old tag: they are never pruned, and the first copy
after the change writes a new folder of the same name beside any old one
(which may be a partial copy). Delete the old-tag folders by hand once newer
copies exist. The uploader's JSON line (see
[its login](#the-off-site-uploaders-login)) says `uploaded`, `failed` with a
category, `busy`, or `not_configured`, and a failed copy never touches the
backup itself: the local set is recorded as usual, and the next pass copies
any of the three newest sets not yet in the folder. A failure that belongs to one set (its copy did
not verify, or Drive stayed unreachable through the retries) is recorded
and the run moves on to the next set; any other failure (the key, the
delegation or the folder) stops the run, since every set would fail alike.

The copy never blocks the Admin or Family portals: it runs only in the
one-shot uploader profile, after the uploader has released its startup
lease, and outside any database transaction, so it holds no work-order or row lock
while files are in flight. Every request has a timeout, retries are
bounded, and the whole copy stops after four hours, an upload still sending
included (a network operation stalled at that moment can hold it up to five
minutes longer); a slow or failed
copy only records its outcome for the pages and the alert below.

The copy acts as the Google Workspace mail integration's delegated mailbox
user, through the same service account key, so Google needs one-time setup
by a Workspace administrator:

1. In the Google Cloud project that owns the service account, enable the
   **Google Drive API**.
2. In the Google Admin console, under Security → Access and data control →
   API controls → Manage domain-wide delegation, edit the service account's
   client ID and add the scope `https://www.googleapis.com/auth/drive`
   alongside `https://mail.google.com/`. Google says a change can take up
   to 24 hours but usually takes effect sooner
   ([domain-wide delegation](https://knowledge.workspace.google.com/admin/apps/control-api-access-with-domain-wide-delegation),
   checked November 29, 2026). Domain-wide delegation lets the key act as
   **any** user in the Workspace domain, so with this scope it can reach
   every user's Drive, not only the delegated mailbox user's (the mail
   scope already reaches every mailbox the same way). Keep this service
   account in a Google Cloud project used for nothing else (not, for
   example, a project shared with the ParishKit Sync tools), limit who can
   create or download its keys, and replace a key that may have been
   exposed.
3. Create the backup folder, preferably in a **shared drive** so it does not
   belong to one person, and add the delegated mailbox user to that shared
   drive as **Content manager** (a My Drive folder owned by that user also
   works).
4. In the portal, paste the folder's link, select **Test access**, and save
   once the test succeeds. The test writes one small file and trashes it
   again, as the delegated user; the Google Workspace credential installer
   runs it, since the web application has no key and no network access.

The Backups page and the administration home show when a set was last
copied. The scheduler raises the `backup_offsite_failed` operational incident
(CRITICAL) when the newest copy attempt failed, when one of the three newest
sets tried still has a failed copy of its own (the Backups page then names
it, even though newer sets were copied), or when a backup finished
more than six hours ago and its copy recorded nothing (the copy was killed,
lost its database connection or could not read the saved folder link before
it could record an outcome). That holds from the first backup after the
folder is first configured or turned back on, before any copy has succeeded;
a backup taken while copies were off is not expected on Drive. It resolves
the incident on the next successful copy or when off-site copies are turned
off. The page names the cause in plain language. The process log's
WARNING `task_failed` line with `failure_kind` `backup_offsite_failed`
carries only the category, as `drive_failure` (`authorization` when Google
names a fault of the key or its permissions, most often a missing Drive scope,
`api_disabled`, `not_found`, `permission`,
`credential`, `verification`, `unavailable` or `unexpected`). A passing failure
of Google's token address is `unavailable`, as one of Drive itself is
([#4105](https://github.com/epiphany40223/parishkit/issues/4105)): the copy is
tried twice more within about a minute, then with the next backup. When Google
refused the copy because the server's date and time are wrong, it is
`unavailable` too, and one more line names `failure_kind`
`google_refused_for_clock`
([#4066](https://github.com/epiphany40223/parishkit/issues/4066)): correct the
time and leave the key alone.

Before uploading a set, the copy checks each sealed file against the
SHA-256 the set's manifest recorded when it was written. A set that no
longer matches (a failing disk, or a file changed by hand) is never
uploaded: its copy is recorded as `verification`, an ERROR `task_failed`
line names `failure_kind` `backup_set_mismatch`, and the copy moves on to
the next set. That set on the host is damaged and cannot be restored;
check the host's disk, and do not rely on it.

A copy stopped by a time limit is recorded, and shown on the page, as
`unavailable`, like a Drive outage. What tells the two apart is a WARNING
`task_failed` line logged when the limit stops the work, whose `timeout`
names the limit, with `limit_seconds` and `elapsed_seconds`:
`drive_copy_budget` (the four hours ran out: no new set or request
starts, a request's timeout is cut to the time left, and an upload still
sending stops, or a network operation that stalled past them timed out), `drive_retry_budget` (a retry refused because it would
start after those four hours), `drive_request` (one Drive request passed
its own timeout and may still be retried) or `drive_probe_wait` (a **Test
access** check waited more than five minutes and was closed unanswered;
this line comes from the Google Workspace credential installer). The
Drive request timeouts (one minute, or five minutes for each wait while
a file uploads, 15 seconds for a **Test access** check) apply to each
network operation, not to a whole upload, which only the four-hour budget
bounds. These lines are in the process
log of the `backup-uploader` run (the cron job's output) or of the Google
Workspace credential installer, and each is also written to the durable
operational log in the database, as `work_budget_reached`
(`drive_copy_budget`, `drive_retry_budget`) or `task_timed_out`
(`drive_request`, `drive_probe_wait`) with the same limit and elapsed
seconds.

To check the setup by hand from the host, run the smoke check in the
uploader's profile, as [its login](#the-off-site-uploaders-login) shows;
`--send` also uploads the newest complete local set bound to its run row,
into a set folder tagged with this deployment's identity as a real copy
would, so the next copy finds it complete and reuses it and retention
prunes it like any other. The backup profile refuses the check: it has no
route to Drive. The [smoke tools guide](stewardship-smoke-tools.md)
describes its output.

### The off-site uploader's login

The dedicated off-site uploader
([#235](https://github.com/epiphany40223/parishkit/issues/235)) is being
added in steps. The expand release adds its login,
`pk_stewardship_backup_uploader`, its one-shot `backup-uploader` profile
(its own offline network plus `application-egress`, never `backend`), its
source rule and its copy, `upload`, which is the profile's command. Until
the contract release the backup profile's own copy ran too, under the same
copy lock; since the [contract release](#upgrading-to-the-contract-release)
the uploader alone copies, and the backup login can no longer record a copy
outcome or choose a run's completion time. The uploader copies with the
same three files, budgets, retries, outcome rows, alert and Drive
retention, and these rules for which sets it copies:

- only a set whose manifest digest has a backup run row in the database,
  and whose name is that row's start time (to the second, in UTC), with
  the row completed within 24 hours of it. A set with no row at all is
  ignored (a hand copy, a half-restored set); a set whose rows do not
  match its name is refused as `verification`, like a damaged set, on
  every run while it is the newest;
- only a set newer than the newest set already copied to the folder. An
  older set is silently left alone, even one whose own copy failed: the
  newest set is the one a restore needs, and the older one stays on the
  host;
- only regular files: a set file that is a link, or a `manifest.json`
  larger than 64 KiB, is refused as `verification`.

```text
docker compose ... run --rm backup-uploader
docker compose ... run --rm backup-uploader upload --config UPLOADER_CONFIG \
  --wait-lock SECONDS
docker compose ... run --rm backup-uploader database-sources --config UPLOADER_CONFIG
docker compose ... run --rm --entrypoint pk-stewardship backup-uploader \
  smoke --config UPLOADER_CONFIG --target backup_drive \
  --delegated-email ADDRESS --folder-link LINK [--send]
```

`UPLOADER_CONFIG` is the `backup-uploader` service configuration
(`config/services/backup-uploader.yaml`). Run plainly (as cron does), the
uploader prints nothing when it has nothing to do: when another copy holds
the copy lock, nothing is pending, the database cannot be reached or is
mid-upgrade, or offline work holds the startup interlock. A database that
refuses its login (a missed `database-grants`, or a source rule not in
force) logs one WARNING `startup_rejected` line. When it copies or records
anything it prints one JSON line (`state`, `sets`, and `failure_kind` for
a failure). `--wait-lock SECONDS`
(at most four hours) waits for a copy already running instead, prints a
line whatever happens, and reports `busy` when the wait expires, which
also records a `task_timed_out` entry (`lock_timeout`) with the limit and
the time waited. The scripted upgrade also passes `--require-digest`, which
adds `required_copy`: whether the database records a verified copy of that
set in the current folder, whichever run made it. With it the uploader
admits the schema the upgrade's step-1 backup admits, not only the current
one, so a repeated upgrade whose migrations stopped partway can copy its
new set ([deployment runbook](stewardship-deployment-runbook.md#scripted-upgrade),
*Migrations that stopped partway*). Mid-upgrade, a plain run still stays
silent and a `--wait-lock` run alone still reports `schema`. `smoke --send` from this
profile copies the newest local set only when its run row matches its
name, under the same copy lock, as the uploader's own login. The login's password file is an
ordinary runtime password, `credentials/database/backup-uploader` unless
`postgres.password_files` moves it. Two scripts support only some of those
moves, and both refuse before they stop anything: the upgrade script's
password check mounts only the runtime root, so a file outside it refuses
the upgrade; `pk-restore` keeps only a file at the default path, so for an
image with the uploader it refuses a deployment YAML or rendering that
moves it (restore such a deployment by hand). It is the first login an
existing deployment gains with a password: the upgrade that brings it
creates the file (`retarget-image`) and then the login
(`database-grants`). Because a dump holds no roles, the file and the
cluster's stored password can disagree after a same-host restore of an
older set or a lost file, so every check compares the file with the stored
SCRAM verifier: the upgrade script before it stops anything,
`database-grants` before any grant, and
`pk-stewardship uploader-password-check` by hand (below). A mismatch names
the recovery below.

### Uploader lost-file recovery

Use this when the uploader's password file is lost, or no longer matches
its login (the upgrade script, `database-grants` or `pk-restore` says so).
Nothing else changes, and no other login's password is touched.
`retarget-image` and `database-grants` are offline commands: they need
the startup lock that every running service holds shared, so they refuse
while any of them runs.

1. Confirm that a backup completed within the last 24 hours (the System
   health page, or `stewardship-backup.log`), or take one now by hand (see
   [The nightly backup](#the-nightly-backup)). Step 7's `database-grants`
   refuses without one, and it runs with the services already stopped.
2. Comment out the uploader's cron line, if installed, and the backup's
   cron lines (the scheduled and the request one), so that no one-off run
   contends for the startup lock while the services are down.
3. Stop every online service except caddy, postgres and valkey, as an
   upgrade does in its steps 1 and 2: first the background services
   (every running service but web, caddy, postgres and valkey), then web.
   Caddy keeps serving the maintenance page. The running list is
   `docker compose ... ps --services --status restarting --status running`,
   so that a service that keeps restarting is stopped too; stop by those exact
   names with `docker compose ... stop NAME ...`.
4. Drop the login, as the operator through the socket. It owns nothing (its
   grant admission refuses ownership), so `DROP OWNED` only revokes its
   grants in this database and its `CONNECT`; its outcome rows stay:

   ```text
   docker compose ... exec -T postgres psql --username pk_stewardship_operator \
     --dbname DATABASE -v ON_ERROR_STOP=1 \
     -c 'DROP OWNED BY pk_stewardship_backup_uploader' \
     -c 'DROP ROLE pk_stewardship_backup_uploader' </dev/null
   ```

5. Move any stale password file out of the credentials tree (for example
   to a root-only directory), so nothing is at its path.
6. Run `retarget-image` with the image the deployment already runs (the
   rendered Compose file's `web` image), as the
   [deployment runbook](stewardship-deployment-runbook.md) shows. It
   creates the absent file and reports it as `passwords_created`.
7. Run `database-grants`, which creates the login from that file (it
   needs the recent backup of step 1):
   `docker compose ... run --rm database-provision database-grants --config PROVISION_CONFIG --confirm-deployment UUID`.
8. Prove the login:
   `docker compose ... run --rm backup-uploader database-sources --config UPLOADER_CONFIG`
   (its source rule) must report that the sources match, and the password
   must match the stored verifier:

   ```text
   docker compose ... exec -T postgres psql --username pk_stewardship_operator \
     --dbname DATABASE -At \
     -c "SELECT rolpassword FROM pg_authid WHERE rolname='pk_stewardship_backup_uploader'" </dev/null |
   docker run -i --rm --init --network none --user 10001:10001 --read-only \
     --cap-drop ALL --security-opt no-new-privileges:true \
     --mount type=bind,source=RUNTIME_ROOT,target=RUNTIME_ROOT,readonly \
     --mount type=bind,source=/path/to/deployment.yaml,target=/run/operator.yaml,readonly \
     IMAGE uploader-password-check --config /run/operator.yaml
   ```

   It prints only `match` or `mismatch`, never the file or the verifier.
9. Start the online services (web, then the background services that step
   3 stopped), and put back the cron lines that step 2 commented out.

During a restore that stopped in step 7 (below), do only steps 4 and 5,
then resume with `pk-restore --from 7`, or by hand start step 7 again: its
retarget creates the file and its `database-grants --after-restore SET_NAME`
creates the login. A `database-grants` without `--after-restore` would refuse
there, since the restored database holds no recent backup row.

### Stopping a running uploader

A restore or drill must not start while an uploader run is in progress.
The [scripted restores](#scripted-same-host-restore) take the copy lock in
their step 1 (a new host's in step 3; earlier, in the checks, when a killed
run left its staging folder) and wait at most 60 seconds for it (an expiry is logged with
the limit and the time waited, and the run refuses before anything stops);
by hand, confirm that no `backup-uploader` container is running. When one
is running and must be stopped: comment out the uploader's cron line, if
installed; find the container with
`docker ps --filter label=com.docker.compose.service=backup-uploader`; and
wait for it to exit, or stop that exact container by name with
`docker stop NAME` (never by pattern). A stopped upload records no
outcome and leaves at most an incomplete Drive folder, which the next copy
of that set trashes and writes again. Then run the restore.

### The uploader's cron line

Install it once the expand release is deployed and proved (below), every
five minutes, beside request mode:

```text
*/5 * * * * docker compose ... run --rm -T backup-uploader
```

Install it in root's crontab (`sudo crontab -e`) exactly in this form, or
with `root` as the user field in `/etc/crontab` or in an `/etc/cron.d` file
whose name has only letters, digits, `_` and `-` (cron skips any other, such
as `stewardship.bak`). The `...` is the deployment's own `-f` and `-p`
options, as in
[every command](stewardship-deployment-runbook.md#commands-and-generated-paths):
`compose.json` from the first day on. A line that names another of the
rendered files works as well and needs no change. `docker` may be named by
its path, and `upload` with its options and a redirection of the output may
follow the service. The scripted
upgrade, rollback and restore read exactly those places (and, when run
with `sudo`, the `sudo` user's crontab) and recognize the line by that
command: `docker compose`, `run`, the service `backup-uploader`. A wrapper
script, a `cd ... &&` prefix or the name in a trailing `#` comment is not
the uploader's line to them, and a line in any other user's crontab is not
read. The updater (`parishkit-stewardship-update`) reads only root's
crontab and the system's, even when run with `sudo`, and refuses an update
before it stops anything when the line is in neither.

Do not install the uploader's line through a wrapper or a prefix (`env`,
`timeout`, `nice`, `sh -c`): the upgrade's contract check finds only this
exact form, and refuses on Production without it. Nor does it count a line
with a `%` anywhere (cron ends the command there), compose's `--dry-run`,
or a `run` option it does not know.

It runs `upload` and is silent when there is nothing to do, so one line
covers the scheduled backups, **Take a backup now**, manual runs and the
catch-up after an outage. Send its output off the host as the backup's is.
If the line is missing, the existing check that a backup's copy recorded
something within six hours raises the `backup_offsite_failed` incident,
since the backup itself no longer copies, and the scripted upgrade refuses
on Production while no uncommented uploader line is installed. A restore or drill
disables it with the other backup jobs (the scripted restores refuse while
it is uncommented), and the upgrade's own step 1 runs the uploader itself.

### Upgrading to the expand release

The expand release adds the uploader's login, so its upgrade is a schema
and grant change with the one-time full stop the
[database connection sources](stewardship-deployment-runbook.md#database-connection-sources-2111)
describe: run the [scripted upgrade](stewardship-deployment-runbook.md#scripted-upgrade)
with `STEWARDSHIP_SCHEMA_CHANGE=1`. Its retarget creates the uploader's
password file, and step 4's `database-grants` creates the login. From then
on every upgrade's step 1 runs the uploader after the backup (when the
running release has it): it waits up to 30 minutes for a copy already
running and must report a verified copy of the step-1 set (LOCAL also
accepts `not_configured`), or the upgrade is abandoned before web stops.
After step 1 the host holds the copy lock until the run ends, so a cron
uploader exits at the lock at once (and the upgrade lock above, so no
backup starts either, once the running release's backups take that lock).
Then, with the backup
profile's copy still in place:

1. Prove the login: `database-sources` from the uploader profile (above).
2. Run the probe-only smoke check from the uploader profile, then one
   plain `upload`, which reports nothing pending or copies the newest set.
3. Install the uploader's cron line (above).

### Rolling back the expand release

Comment out the uploader's cron line first: the previous release renders
no `backup-uploader` service, so the line would fail every five minutes,
and the backup profile's own copy is the copier again. The scripted
rollback (and any upgrade to an image without `upload`) refuses before it
stops anything while an uncommented uploader line, in the form
[the uploader's cron line](#the-uploaders-cron-line) gives, is in one of
the places that section names. The rollback
changes the database networks back, so it runs the same full stop in the
other direction; run it from the expand release's checkout, as the
deployment runbook says for every network change. An application-only
rollback of the expand release also needs evidence that the previous
release's image accepts the expanded database; without it, rolling back is
a restore. The left-over login has no source rule in the previous
rendering, so PostgreSQL refuses it, and its password file is unused.

### Upgrading to the contract release

The contract release takes the backup profile off `application-egress`,
removes its own copy, and carries frozen migration 0195, which revokes the
backup login's INSERT on the off-site copy outcomes and its table INSERT on
the run record (the grants that follow give it the run record's other
columns, never `completed_at`). It changes no network PostgreSQL is on, so
there is no full stop: run the
[scripted upgrade](stewardship-deployment-runbook.md#scripted-upgrade) with
`STEWARDSHIP_SCHEMA_CHANGE=1`. An application-only rollback of it is refused,
as for every release with a migration.

Its upgrade (and every later one) checks before it stops anything that the
backup profile has [no route out](#no-route-out-for-the-backup-profile),
and on Production refuses unless steps 1 to 4 below hold. Do them in this
order; every step marked **Approval** changes Production or its host and
needs the Administrator's approval first, so ask for them together, as
this list:

1. **Approval:** deploy the expand release, the one that adds the
   uploader's `upload` ([Upgrading to the expand release](#upgrading-to-the-expand-release)),
   and prove the uploader there (its steps 1 and 2). The contract upgrade
   refuses while the running release has no `upload`.
2. **Approval:** install the [uploader's cron line](#the-uploaders-cron-line),
   uncommented, in the form and one of the places that section gives, so
   copies do not stop with this release. The upgrade prints the lines it
   recognized into its log.
3. Check Docker Engine and Docker Compose.
   `docker version --format '{{.Server.Version}}'` must be 26.0.0 or later,
   or 25.0.5 or a later 25 (24.x, anything older and any pre-release,
   `-rc1` or `~rc1` alike, refuse): those carry the fix for
   CVE-2024-29018, which stops `dockerd`'s embedded DNS server forwarding
   queries for containers on internal networks only. An Engine
   older than 25 also cannot start the services: their health checks use
   `start_interval`, which is new in 25. `docker compose version --short`
   must be 2.24.0 or later, the first that sends `start_interval` to the
   Engine. With an older one each service takes a minute to count as
   healthy, so an upgrade's downtime is much longer, and some newer
   Engines refuse it altogether. If the Engine is older, **Approval:**
   [upgrade it](#upgrading-docker-engine), and Compose with it, in a
   maintenance window. If only Compose is older, **Approval:** upgrade
   [its package alone](#upgrading-docker-engine), at any time.
4. **Approval:** install [the host's `INPUT` drop](#the-hosts-input-drop)
   for the one-shot networks, first in `INPUT` and kept by its unit.
5. **Approval:** run the contract upgrade itself, as above. Before anything
   stops it checks steps 1 to 4 again and runs the egress probe, which
   must reach nothing (below).

LOCAL (pk-local) runs the same checks and only reports them. After the
upgrade, the next cron backup's JSON line no longer carries an `offsite`
field; the uploader's cron line copies the set.

#### Rolling back the contract release

An application-only rollback to the expand release is refused: migration
0195 revokes the backup login's INSERT grants the expand release's backup
still uses (its run row names `completed_at`, and it records its own copy
outcome), so the expand release's grant admission refuses, and the scripted
rollback's advisory check refuses before anything stops. Rolling back is
the deployment runbook's [database-restore rollback](stewardship-deployment-runbook.md#rollback),
with the Administrator's approval:

1. With every online service stopped, restore the database from the set the
   contract upgrade's step 1 took (made by the expand release, before 0195,
   and copied off-site by its uploader).
2. Before anything starts, run `retarget-image` back to the expand
   release's digest, so its image starts against the restored schema.

The uploader's cron line, the `INPUT` drop and the upgraded Engine all stay:
the expand release works with each. Sets made after the contract upgrade
have no run rows in the restored database, so the uploader skips them.

### No route out for the backup profile

Since the contract release the backup worker is on its own internal Docker
network alone. Four routes could still leave it, and the upgrade's
`egress-probe` (run from the new image in a container joined only to that
network, five seconds per attempt) checks each, printing its answers and
the Engine version into the upgrade log and `stewardship-backup.log`:

- direct TCP to two public addresses and to a Google API address the host
  resolved;
- DNS through Docker's embedded resolver (`127.0.0.11`, answered by
  `dockerd` from the host's own network, where no container firewall rule
  sees it) and straight to each of two public resolvers;
- the network's gateway, which is the host itself: every port the host
  listens on at a wildcard address or at that gateway (`ss -Htlnu`), by TCP
  and by UDP, and TCP 80 and 443 always. Those are Caddy's published
  ports: with Docker's userland proxy turned off they have no listener for
  `ss` to show, and Docker forwards them by NAT, which the `INPUT` drop
  below does not see, so only the probe covers them;
- IPv6: every route above is IPv4 and so is the `INPUT` drop, so the
  container must have no IPv6 address but loopback. The rendered networks
  enable no IPv6, and current Engines (Production's included) turn IPv6
  off on a container interface of an IPv4-only network. An address there,
  even a link-local one, could reach the host's `[::]` listeners past the
  IPv4 drop, so the probe names it and the upgrade refuses: upgrade the
  Engine, or file an issue for an `ip6tables` drop, rather than enabling
  IPv6 on these networks.

Any answer refuses the upgrade before anything stops, naming what answered.
Production always has listeners there (Docker publishes Caddy's 80 and 443
on the host's wildcard address, and `sshd` usually listens there too), and
a UDP service can take a datagram without answering it, so the upgrade also
requires [the host's `INPUT` drop](#the-hosts-input-drop) for the whole
`runtime_network.offline` block, whatever the probe says.

A DNS answer through the embedded resolver is the Engine's own forwarding,
which no host rule sees: upgrade Docker Engine to a fixed version (above).
If it cannot be upgraded at once, the advisory's workaround is a per-service
`dns:` address for the backup worker, but that needs a code change here:
file an issue rather than editing the rendered Compose file.

#### Upgrading Docker Engine

Upgrade only with the Administrator's approval and inside a maintenance
window: restarting `dockerd` stops every container (`live-restore` does not
cover a new major version), so the public site is down until the services
come back. Every long-running service has `restart: unless-stopped`, so
Docker starts them again itself. On the host:

1. Record the version: `docker version --format '{{.Server.Version}}'`.
2. Make sure no backup or upload is running: `docker ps` shows no
   `backup-worker` or `backup-uploader` container (wait for it to exit, as
   in [Stopping a running uploader](#stopping-a-running-uploader)), and no
   cron backup is due in the next half hour.
3. Upgrade from the package source the host already uses. Run
   `sudo apt-get update`, then, for Docker's own repository,
   `sudo apt-get install --only-upgrade docker-ce docker-ce-cli
   containerd.io docker-buildx-plugin docker-compose-plugin`, or, for
   Ubuntu's own packages,
   `sudo apt-get install --only-upgrade docker.io docker-compose-v2`.
   Never install a pre-release.
4. Check the new versions of Docker Engine and Compose against the floors
   (above) with the commands given there. If one is still too old, stop:
   its package is held or was not installed by apt; find out which before
   the Stewardship upgrade. Check too that every service is back:
   `sudo docker compose -p PROJECT ps` lists each one running, and System
   health shows no new problem.
5. Check that the `INPUT` drop is still first: `sudo iptables -S INPUT`
   (below). `dockerd` rewrites only its own chains, but a package upgrade
   that also reloads ufw can put ufw's rules ahead of it; restart the
   drop's unit if so.

If only Docker Compose is too old, upgrade its package alone. It holds
nothing but the plugin, so Docker does not restart and the site stays up.
Run `sudo apt-get update`, then
`sudo apt-get install --only-upgrade docker-compose-plugin` (Docker's own
repository) or `sudo apt-get install --only-upgrade docker-compose-v2`
(Ubuntu's own packages), and check `docker compose version --short`.

#### The host's INPUT drop

The upgrade accepts one form only, and refuses on Production without it:

- the `iptables` rule `-A INPUT -s OFFLINE_BLOCK -j DROP` in the filter
  table's `INPUT` chain, where `OFFLINE_BLOCK` is the deployment's
  `runtime_network.offline` (in `config/services/web.yaml`,
  `deployment.runtime_network.offline`; default `172.29.242.0/24`);
- ahead of every rule that could admit that block: in `sudo iptables -S
  INPUT`, every `-A INPUT` line before it must be a `DROP` or `REJECT`, or
  match only loopback (`-i lo`) or a source that does not overlap the block.
  A jump to another chain, such as ufw's `-j ufw-before-input`, counts as
  admitting, so the drop must come before ufw's rules;
- kept by the `stewardship-offline-input-drop.service` unit below, enabled,
  for that block.

A `ufw deny` rule, a native `nft` rule or firewalld can block the same
traffic, but the upgrade cannot read them reliably, so it does not accept
them: install this unit beside them. Do not install `iptables-persistent`
for this: on Ubuntu it conflicts with `ufw` and removes it. Do not run
`netfilter-persistent save` or save `iptables-save` output to
`/etc/iptables/rules.v4` either: that saves Docker's own chains and its
NAT rules for container addresses too, and restores them at boot before
Docker starts. The unit adds this one rule at every boot, after ufw has
loaded its rules and before Docker starts, and nothing else.

The rule drops only traffic from the one-shot networks to the host's own
addresses: PostgreSQL's traffic stays on the bridge between containers, and
Caddy's public traffic does not come from that block.

With the Administrator's approval, before the contract upgrade, on the
host, with `OFFLINE_BLOCK` replaced by the block in both service lines:

```text
sudo tee /etc/systemd/system/stewardship-offline-input-drop.service >/dev/null <<'EOF'
[Unit]
Description=Stewardship: drop traffic from the one-shot Docker networks to this host
After=ufw.service
Before=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStartPre=-/usr/sbin/iptables -w 5 -D INPUT -s OFFLINE_BLOCK -j DROP
ExecStart=/usr/sbin/iptables -w 5 -I INPUT 1 -s OFFLINE_BLOCK -j DROP

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now stewardship-offline-input-drop.service
sudo iptables -S INPUT
```

The last command must list `-A INPUT -s OFFLINE_BLOCK -j DROP` as the first
`-A INPUT` line. Starting the unit again removes its earlier copy and puts
the rule first, so after enabling or reloading ufw, or anything else that
inserts `INPUT` rules, run `sudo systemctl restart
stewardship-offline-input-drop.service` and check again; until then the
upgrade refuses, naming the rule ahead of the drop. If
`runtime_network.offline` ever changes, remove the old rule (`sudo iptables
-D INPUT -s OLD_BLOCK -j DROP`), edit both lines of the unit, then run
`sudo systemctl daemon-reload` and restart the unit.

### A copy named in the future

If the host's clock ran ahead while a copy was made, the database records a
copy named for a time that has not come yet. The uploader leaves such a
copy out when it decides which sets are newer than the newest copy (newer
sets still copy), logs a WARNING `task_failed` line with `failure_kind`
`backup_offsite_future_copy` on each run that has sets to copy, and names
the set in its JSON line's `future_copies`. While that folder is on Drive,
Drive pruning pauses (`backup_retention_paused_future_set`). Fix the
clock; once a correctly named set has been copied, move the future-named
set folder to the Drive trash by hand and remove the same set from
`backups/` on the host. Pruning then resumes.

## Checking

The scheduler raises the `backup_rpo_breach` operational incident, through
the configured alert routes, when no backup has completed in the last 24
hours, once the deployment is in Production or has ever backed up, and
resolves it when one has. When it fires: an Administrator chooses **Take a
backup now** on System health. If that is not picked up or does not finish,
run the backup by hand on the server. If the backup
refuses, the log names only categories, so check the usual causes in
turn: the recipient key file is present and readable; the `backups`
directory is owned by `10001:10001` with mode `0700`; the authority store
lies inside the archived trees; no offline work (a migration or an upgrade)
holds the startup lock; the database schema matches the running image (an
image changed without its migration refuses; in the middle of an upgrade,
the [deployment runbook's migrate step](stewardship-deployment-runbook.md#upgrade)
says how to take the backup under the previous image); the configuration,
credentials and media trees hold only regular files and directories (no
symlink) and stay under 256 MiB together; and, when a
`failure_kind` is `database_unavailable` (the command's own connection,
before the dump) or `backup_dump_failed` (the dump itself), that the
database is running and reachable and the backup login's password file
still matches (the health command in the web container checks the database; the
[operator diagnostics ledger](stewardship-operator-diagnostics-reviews.md)
records how these log values were checked). A `failure_kind` of
`database_write_refused` is not an outage: the database answered, but a
constraint or guard refused the write. It can clear on the next retry (an
expired lease or an unreleased gate); if it repeats for the same task, the
data or the code needs a look. The backup also refuses when
it does not run under its own profile and database login (a changed Compose
file, a root user, a writable root filesystem or an extra or writable
mount), so rerender with `retarget-image` if the Compose file was edited
by hand.
Fix the cause, run it again, and
confirm the off-host copy holds the newest set's three files (for Google
Drive, the Backups page shows the newest copied set). The
[gate round 3 ledger](stewardship-gate-round3-fixes-reviews.md) records how
this checklist was checked against the code.

### Checking the kept keys

Every backup succeeds, is copied and stays green whether or not a kept
private key can open it: only opening a set proves that. After the
pre-activation drills, check the kept keys every three months, and again
whenever the `backup_recipient_changed` warning appears or a key copy moves
to new storage. Download the newest set's folder from the Google Drive
folder (or copy it from the host) to the machine that holds the keys.

A quick check of a key copy needs no Docker: copy the set's
`manifest.json` into the folder that holds that copy of the private key
and, in a terminal in that folder, run the manifest key check (OpenSSL 3.5
or newer, as [the key computer's openssl](#the-key-computers-openssl) says).
On Linux or Windows (Git Bash):

```sh
tr -d '\r' < manifest.json | sed -n 's/^ *"key_check": "\([A-Za-z0-9+/=]*\)",*$/\1/p' | openssl base64 -d -A | openssl pkeyutl -decap -inkey stewardship-backup.key | openssl dgst -sha384 -hmac pk-stewardship-backup-key-code-v3 -r | cut -c1-16
```

On a Mac:

```sh
tr -d '\r' < manifest.json | sed -n 's/^ *"key_check": "\([A-Za-z0-9+/=]*\)",*$/\1/p' | "$(brew --prefix openssl)/bin/openssl" base64 -d -A | "$(brew --prefix openssl)/bin/openssl" pkeyutl -decap -inkey stewardship-backup.key | "$(brew --prefix openssl)/bin/openssl" dgst -sha384 -hmac pk-stewardship-backup-key-code-v3 -r | cut -c1-16
```

It asks for the passphrase if the key has one and prints a code of 16
hexadecimal digits, which must equal the manifest's `key_check_code`. The
code `b8d98e8c7a91e8a1` means `openssl` failed (its error is printed above
it). Any other code means that this copy is not the set's key: `openssl`
prints no error for a wrong key. The manifest's `recipient_fingerprint`
names the set's key; compare it with the one recorded with the key. Run
`wc -c stewardship-backup.key` too: it must print `172`, or `347` with a
passphrase. The check covers the key copy only: anyone with the public key
can write a check value, so it does not prove the set opens. For that, run
[Restore for real](#restore-for-real) step 2's `backup-open` on
`database.pgdump.sealed` once per kept copy of the private key, each time
into a new, empty output directory. Each copy must open the file and print
the `recipient_fingerprint` recorded with the key. Record the date, the set
name and which copies opened it in the parish's operations notes, then
delete the decrypted files. A copy that is refused is not the installed
public key's pair: find out why before relying on any backup.

## Restore drill

**Never back up from a disposable drill host.** A set restored onto a second
host carries the source deployment's off-site Drive folder, its Google
Workspace key and its deployment identity, so the copy's tag is the same.
One `backup-uploader` run there (or a `backup-worker` run of a release
before the uploader's contract), whether by hand, from a copied cron job or
by following step 9, uploads that host's restored state into the source
deployment's live Drive folder and then prunes the source deployment's own
sets as though they were its own. On a drill host, never run
`backup-worker` (request mode included), never install the backup,
request-mode, off-site uploader or off-host copy cron jobs (the uploader's
line alone would upload into the live folder and prune it), never
run `smoke --target backup_drive`, and skip step 9. Only the same-host run
on the validation deployment itself backs up after the restore.

Three more guards on every drill host:

- **Build it fresh**, from a clean operating system image, never from a
  snapshot or backup image of the live droplet. A clone carries the live
  host's root crontab with its backup jobs, and every service is
  `restart: unless-stopped`, so a clone boots the whole stack on its own
  and its first cron backup uploads into the live folder and prunes it.
- **Check the crontabs before step 4**: `sudo crontab -l -u root` and
  `crontab -l` as the operator user, and the files in `/etc/cron.d`, must
  show no backup, request-mode, off-site uploader (`backup-uploader`) or
  off-host copy job.
- **Block outbound traffic** as a backstop, so nothing on the host can
  reach Google. A host firewall such as `ufw` does not stop containers,
  because Docker's own rules bypass it. For a manual drill, once step 3 has
  pulled the image, use the provider's firewall (for example a
  DigitalOcean Cloud Firewall on the droplet) and allow outbound traffic
  only for your SSH session. Step 7's `pull` then fails harmlessly: the
  image is already there from step 3. A
  [scripted drill](#scripted-replacement-and-drill-restore) still needs the
  host's own network while it runs: it pulls the image during its checks,
  step 5 may pull the `postgres` and `valkey` images, and its origin check
  resolves the public name. So block container traffic instead, before the
  run, in the `DOCKER-USER` chain. Containers then have no route out, while
  the host's own pulls and DNS still work. Add the provider's firewall only
  after `pk-restore` finishes.

  ```sh
  out=$(ip route show default | awk '{ print $5; exit }')
  sudo iptables -I DOCKER-USER -o "$out" -j DROP
  sudo ip6tables -I DOCKER-USER -o "$out" -j DROP  # where Docker uses IPv6
  ```

  The rule outlasts a Docker restart but not a reboot: after a reboot, add
  it again before anything starts.

On a drill host,
[`pk-restore --drill`](#scripted-replacement-and-drill-restore) runs
steps 1 to 8 and enforces the web-only rule itself. It refuses on a host
that holds a deployment, lacks the drill marker or is the public origin's,
and it starts `web` with no route out. The three guards above still apply,
with the `DOCKER-USER` rule as the scripted drill's outbound block.

A drill that only counts rows proves nothing about startup, so the drill
rehearses [Restore for real](#restore-for-real). Before the pre-launch gate,
and whenever the restore procedure changes:

- **Before activation**, run the whole procedure on the validation
  deployment itself, still in Testing mode, restoring its own newest set.
  Its credentials and mail routing are the ones it already uses, so every
  step, including starting the background services, is safe. Then rehearse
  the replacement-host steps too: restore the same set onto a second,
  disposable host that is not on the public DNS, through web's health check
  in step 8, starting `web` alone there (`caddy` cannot obtain a certificate
  for a host that is not on the public DNS), never running `backup-worker`
  or its cron jobs there (see the warning above), and destroy that host
  afterwards. The same-host run skips steps 3 and 5, and a real replacement
  is when they matter. Testing mode has no delivery pause (the controls exist
  only for the Production campaign), so in the same-host run's step 8 keep
  the scheduler, worker, mail-dispatch and installers stopped until the
  comparison is done, then start them.
- **After activation**, never start a second live copy of Production. Use a
  disposable host that is not on the public origin's DNS, run the procedure
  only up to starting web and checking its health in step 8, and never start
  the scheduler, worker, mail-dispatch, installers, `caddy` or
  `backup-worker` there, nor install its cron jobs: the set carries every
  Production credential, the live Drive folder and every Family's data.
  Destroy the host and its disks afterwards.

Whenever CI's operational job runs (a manual dispatch, or a non-draft pull
request whose changed paths can affect the operational scenarios), it also
rehearses most of this automatically (#305), with the image CI builds from
the release image's Dockerfile. That job's Production scenario completes
the setup wizard against fake providers, then, with a throwaway ML-KEM-1024
key pair checked by the image's `backup-key-check`, runs `backup-worker`
exactly as the cron job does and
follows this procedure with the same image. Step 1 is partial: it stops
every online service but leaves `postgres` and `valkey` running, with no
cron jobs to disable. Step 2 runs whole (the manifest digest, `backup-open`
of both files with the key's fingerprint, `restore-check` with the dump as
well as the manifest), followed by a
[comparison](#comparing-a-set-with-another-release) that must report
`same`. Step 3 is replaced by emptying the scenario's PostgreSQL data
directory, so the same host stands in for a replacement with a new, empty
PostgreSQL. Step 5 runs whole. Of step 6 it runs the load, with the same
three files, and the check after it, not the two clean-ups at its end. Of
step 7 it runs only `database-grants --after-restore` (the set's image is the
one already running). Step 8 starts `web` alone and checks
its health, as on a drill host, and step 10 deletes the decrypted copies.
It skips step 4 (the files never left the scenario's host; it only checks
that the archive holds every tree and the record) and step 9. It passes
only when every table holds exactly the rows it held at the backup, the setup's invariants hold
again and `web` reports healthy. It does not replace the drill: it never
touches a real host, the kept copies of the private key, Google Drive or a
mail provider.

The drill returns the validation deployment to the backup's moment, so run
it when staff have no unsaved work in progress, taking the backup
immediately before it. Run both pre-activation drills on the deployment
that goes live: if a schema change forces a reinstall before the gate, run
them again afterwards. The gate approves the evidence of both
pre-activation runs. Record the date, the set name, the manifest digests,
the image digest, the `restore-check` report, the set's
`recipient_fingerprint`, which kept copies of the private key opened it and
the outcome in the parish's operations notes, then delete the decrypted
files. To check each copy, run step 2's
`backup-open` once per copy, each time into a new, empty output directory:
`backup-open` refuses to write over an existing file, and that refusal
prints the same generic error as a key that does not match. A copy that
does not match is refused; one that opens the set prints the same
`recipient_fingerprint`.

## Restore for real

**Use the script.** The normal way to restore is `pk-restore`: on the
deployment's own host the
[scripted same-host restore](#scripted-same-host-restore), on a new host the
[scripted replacement](#scripted-replacement-and-drill-restore). It checks
everything first, stops at the first thing that is wrong, and names the step
to go on from. You still open the set yourself (step 2) and do the end of
step 8 and steps 9 and 10. If it refuses or stops, mend what it names and run
it again. If PostgreSQL's files are lost or damaged but the server works, start
with [The database is gone, the server is not](#the-database-is-gone-the-server-is-not).

**By hand only when the script can't run:** it says "restore by hand", or it
does not start on this host and you cannot mend that. The steps below are then
the whole procedure, in the script's order. If it said so in its step 4, it had
already moved the files: read the points here, enter `offline`, do step 2's
last check (which commands the image has), and go on in step 4 at "Then keep
the host's own password file". Before you start:

- **Do every step, in order.** A step that does not apply says so. If a
  command fails, stop there and mend the cause. Then repeat that step; steps
  4 and 6 say how.
- **What can be lost.** Everything recorded after the set was made is gone
  once step 6 has loaded it. Until then nothing is lost, and the end of step 4
  says how to go back. To keep a copy of what is newer than the set, run one
  more [backup](#the-nightly-backup) after step 2 and before step 4, while the
  database still runs. A backup also deletes old sets, so first copy the
  directory of the set you restore to another place. Also
  [list the answers that will be lost](stewardship-answers-after-backup.md#make-the-list-by-hand),
  between steps 1 and 4: afterwards nobody can say which Families must submit
  again.
- **Never show a password or a key** with `cat` or an editor, and never paste
  one. No step on the host needs it. Only step 2 asks for the private key's
  passphrase, on the computer that holds the key.
- **On a server with the updater**
  ([how to tell](stewardship-deployment-runbook.md#on-a-server-with-the-updater)),
  the steps by hand take none of its locks, so an update could start in the
  middle. First do that section's step 1, which turns its timer off and waits
  for a running update, and let nobody run an update, a rollback or
  `pk-restore` meanwhile. After step 8 here, do its steps 5 and 6. *Not tried
  by hand.*
- **Tried by hand** on a test server on December 26, 2026: steps 1, 2, 4 and
  6 to 8, on the deployment's own host, until the site was up and closed for
  review. The parts marked *not tried by hand*, and the steps for a
  replacement host, were written from what `pk-restore` does.

Work on the host in one root shell inside `tmux` (`sudo -i`, `tmux`, then
`bash`), so that a lost connection stops nothing; `tmux attach` brings it
back. In every block below, replace `docker compose ...` and each word in
capitals before you paste it, and write the values down now. First enter this,
and again in every new shell. Steps 2 and 7 use it to run a command in the
set's image with no network:

```sh
offline=(docker run --rm --init --network none --user 10001:10001 --read-only
  --cap-drop ALL --security-opt no-new-privileges:true
  --tmpfs /tmp:rw,nosuid,nodev,noexec,mode=1777)
```

`IMAGE` is the set's image (step 2), `RUNTIME_ROOT` the runtime root
(`/opt/parishkit`), `DEPLOYMENT_YAML` the deployment YAML
(`/etc/parishkit/stewardship-deployment.yaml`), `PROJECT` the Compose
project, `SET_NAME` the name of the set's directory, and `UUID` the
deployment's UUID. `WEB_CONFIG`, `PROVISION_CONFIG`, `RECOVERY_CONFIG` and
`UPLOADER_CONFIG` are `web.yaml`, `database-provision.yaml`,
`admin-recovery.yaml` and `backup-uploader.yaml` in
`RUNTIME_ROOT/config/services`
([Commands and generated paths](stewardship-deployment-runbook.md#commands-and-generated-paths),
which also says what to add to the `"${offline[@]}"` commands when the
deployment YAML puts a store or a credential outside the runtime root, or the
runtime root is a Docker volume).

Restoring a set taken under v1.28.0 or earlier onto a deployment that has
run a later release needs the old connection limits first: database roles
belong to the cluster, so the restore keeps the later limits, and the
set's image refuses them in step 7 (`database-grants --after-restore`) and
at every service's start. Run the block in the deployment runbook's
[Connection limits (#2333)](stewardship-deployment-runbook.md#connection-limits-2333)
before step 1, by hand or before `pk-restore`.

On the deployment's own host, also check PostgreSQL's lock table before
step 1, while the Compose file is still the one the deployment runs (step
4 replaces it with the set's). Step 6's one-transaction load locks every
object it drops and recreates, about 18,000, which the default
`max_locks_per_transaction` of 64 cannot hold (#2625):

```sh
docker compose ... exec -T postgres psql --username pk_stewardship_operator \
  --dbname DATABASE_NAME -At -c "SHOW max_locks_per_transaction" </dev/null
```

It must answer at least 512. A smaller answer means `postgres` started
before its Compose file rendered the setting, or runs a release that
renders none. When the Compose file's `postgres` command names
`max_locks_per_transaction=512`, recreate it with `docker compose ... up
--detach --wait postgres`. Otherwise (a release before #2625) raise it as
the operator with `ALTER SYSTEM SET max_locks_per_transaction = 512`, then
`docker compose ... restart postgres`; the setting stays in the data
directory's `postgresql.auto.conf`, and a later release's rendered command
overrides it. Either way the database restarts for a few seconds and the
services reconnect; check again. `pk-restore` refuses on its own while the
answer is below the rendered value.

A real restore follows the launch scope's
[manual restore procedure](../plans/stewardship/v1-launch.md#manual-restore-for-v1-replaces-item-2)
and the deployment runbook's [rollback](stewardship-deployment-runbook.md#rollback).
Commands below follow the deployment's usual `docker compose` prefix: the one
rendered Compose file the deployment runs (`compose.json`, or the one it
already runs under) and its fixed project name. Paths are the default
layout; where the deployment YAML overrides a path, use that path instead.
`docker compose ... exec -T` passes the shell's standard input to the
container, so a command that needs none ends in `</dev/null`: run from a
script (a `bash -s` here-document, say), it would otherwise swallow the
rest of the script. On the local laptop environment, see
[Restoring on pk-local](stewardship-local-environment.md#restoring-on-pk-local)
for where its commands differ.

1. **Stop.** Disable the host's backup and off-host copy cron jobs and timers,
   including the five-minute request-mode entry and the off-site
   uploader's five-minute line (it names `backup-uploader`), until step 9: a backup that starts mid-restore would archive a mix of old and
   restored files, record itself as the newest set and be copied off the
   host. Then stop every online service and `caddy`. The first command lists
   the services: name in the second every one but `postgres` and `valkey`, so
   also each `credential-installer-...` in place of `INSTALLERS`:

   ```sh
   docker compose ... config --services
   docker compose ... stop caddy web worker scheduler mail-dispatch config-installer INSTALLERS
   ```

   Then wait for any backup already running to finish, as a reinstall
   does: `docker ps --filter name=backup-worker` must list no container,
   and no `backup-uploader` container may be running
   ([Stopping a running uploader](#stopping-a-running-uploader)). A
   backup keeps running after its dump while it copies to Google Drive, and
   one still archiving files when step 4 moves the trees records a mixed set
   as the newest. A copy can run for about four hours (no new set starts
   after that, and an upload already under way can take a little longer),
   so schedule a restore or a drill away from the backup cron times. Leave
   `postgres` and `valkey` running (step 8 recreates `valkey`). The scheduler,
   worker and mail-dispatch services stay stopped until step 8. Unlike an upgrade,
   which keeps `caddy` up to show its maintenance page, a restore stops it
   too: step 4 replaces the configuration tree its Caddyfile comes from,
   and it must not keep serving the previous release's static files.
2. **Open the set.** Normally that is the newest one. **After an update that
   failed in the middle of its migrations, take the set from before them:** the
   backup that the update's first run made at its start. A set made since, by a
   schedule or by a repeat of the update, can't be restored
   ([#3871](https://github.com/epiphany40223/parishkit/issues/3871)). The right
   one is the newest whose `application_version` is the release the site ran
   before the update; if that is the same for all, go by `image` instead. Its
   name is also in the first run's `/var/log/stewardship-upgrade-TIMESTAMP.log`.
   To go back to the previous release after an update that finished, take the
   update's own backup too. This lists the sets, the newest last:

   ```sh
   grep -HE '"(application_version|image)"' RUNTIME_ROOT/backups/*/manifest.json
   ```

   Then find the manifest digest the deployment
   recorded for this set, before anything is restored: the restored
   database will not hold it, because a set's own row is written after its
   dump. Take it from the JSON line the backup printed, kept off the host.
   While the source deployment's database still runs (a drill, or a
   rollback on the same host), its record has it too. Run this on the
   source deployment's host, never on a replacement or drill host, whose
   database does not hold the row. `DATABASE_NAME` is the deployment YAML's
   `postgres.name` (`stewardship` unless it sets another), and `set_name` is
   the name of the set's directory. It lists the last seven days of backups; for
   an older set, raise the `7`:

   ```sh
   docker compose ... exec -T postgres psql --username pk_stewardship_operator \
     --dbname DATABASE_NAME -c "SELECT to_char(started_at AT TIME ZONE 'UTC',
     'YYYYMMDD\"T\"HH24MISS\"Z\"') AS set_name, manifest_digest,
     recipient_fingerprint FROM stewardship_backup_run
     WHERE completed_at >= (SELECT max(completed_at) FROM stewardship_backup_run)
     - interval '7 days' ORDER BY completed_at DESC" </dev/null
   ```

   If the host is lost and no printed line was kept off it, nothing proves
   where the set came from; say so in the restore notes. Then, on the
   machine with the private key, confirm the SHA-256 of the set's
   `manifest.json` (`sha256sum manifest.json`, or `shasum -a 256` on macOS)
   equals that digest, and
   decrypt both files with
   `pk-stewardship backup-open --key PRIVATE_KEY_FILE --input database.pgdump.sealed --destination database.pgdump`
   and the same for `files.tar.sealed`. Each prints the kind, size and
   digest, which must match the manifest, and the key's
   `recipient_fingerprint`, which must match the one recorded with the key.
   Run it from the release image, with Docker and no network: the image
   is `linux/amd64` (Docker Desktop runs it on other machines by
   emulation), its entry point is `pk-stewardship`, and it runs as your
   own user. Mount the key folder (`KEY_DIRECTORY`, such as
   `~/stewardship-backup-key-YYYY-MM-DD`) and the set's directory
   read-only and an empty private output directory writable:

   ```text
   docker run --rm --network none --user "$(id -u):$(id -g)" --read-only \
     --cap-drop ALL --security-opt no-new-privileges:true \
     --mount type=bind,source=KEY_DIRECTORY,target=/keys,readonly \
     --mount type=bind,source=SET_DIRECTORY,target=/set,readonly \
     --mount type=bind,source=OUTPUT_DIRECTORY,target=/out \
     IMAGE backup-open --key /keys/stewardship-backup.key \
       --input /set/database.pgdump.sealed --destination /out/database.pgdump
   ```

   A private key with a passphrase needs it once per file. Add `-it`
   after `docker run` and `backup-open` asks for it without echo. Where
   no terminal is attached, give it in a file instead, and never keep that
   file with the key: make a new private folder outside the key folder and
   any cloud-synced folder with `PASSPHRASE_DIRECTORY=$(mktemp -d)` (mode
   `0700`), write the passphrase on the first line of `passphrase` there,
   add `--mount type=bind,source="$PASSPHRASE_DIRECTORY",target=/pass,readonly`
   and `--passphrase-file /pass/passphrase`, and delete the folder
   (`rm -rf "$PASSPHRASE_DIRECTORY"`) right after the command. There is no
   option or environment variable that takes the passphrase itself.

   `backup-open` reads only the seed form the making command writes (172
   bytes, 347 with a passphrase). It refuses a key OpenSSL wrote in its
   default form and prints the `openssl pkey` command that rewrites it.

   **What a refusal means.** Each refusal is one sentence: the key's
   fingerprint is not the one the file is for, the file is truncated, its
   data or header was changed, or it is not a sealed backup. A file sealed
   before the [switch to the openssl key](#the-switch-from-the-x25519-key)
   (it starts with `PKBK1`) is refused with "This backup was sealed in the
   older format, which this release cannot open.": nothing in this release
   opens it, and every such set was to be deleted after the switch.

   **Which image opens a set.** Run `backup-open` from the image the
   set was taken under: the manifest's `image` (its `application_version`
   is the release); `restore-check`, below, names it too. A set taken
   before the manifest recorded its image is opened with the release the
   operators' records name for it. In a drill, record which image opened
   each set. Never restore a set into a release that cannot take it:
   re-install the release that made it, then restore with that release.

   Copy `database.pgdump`, `files.tar` and the set's `manifest.json` to the
   host over a private channel, into one new folder that only root can open,
   and `cd` to it, also in every new shell: every command on the host that
   names one of the three expects to run there.

   Then, still before anything changes, check the set against the image
   you will restore it with: normally the set's own, which its manifest's
   `image` names, or the current release if you mean to keep it. The check
   opens no database and reads no secret. `SET_DIRECTORY` is now that new
   folder on the host. First make the three files root's, with
   `chown root:root database.pgdump files.tar manifest.json`: this container's
   root can't read a file that only another login may read.

   ```text
   docker run --rm --network none --user "$(id -u):$(id -g)" --read-only \
     --cap-drop ALL --security-opt no-new-privileges:true \
     --mount type=bind,source=SET_DIRECTORY,target=/set,readonly \
     IMAGE restore-check --manifest /set/manifest.json
   ```

   It prints one JSON report. Exit 0 (`"result": "match"`) means the set's
   applied migrations are exactly the image's, so the services will start
   on the restored database. After exit 3 (`"mismatch"`) or exit 4
   (`"swap_pending"`), look at `backup.image` in the report. **If it is not
   the IMAGE you ran the check in**, re-install the release it names, check
   the set again with that image and restore with it, never with this one.
   (`null`: use the image in the operators' notes.) **If it is the same image
   and the exit is 3**, no image takes this set: restore another one. **If it
   is the same image and the exit is 4**, the set was taken by a repeated
   deploy whose migrations had stopped partway, of the users release between
   that upgrade's two migrations
   ([Users upgrade](stewardship-deployment-runbook.md#users-upgrade-952)) or
   of any later release (*Migrations that stopped partway* under the
   deployment runbook's
   [Scripted upgrade](stewardship-deployment-runbook.md#scripted-upgrade)).
   Such a half-migrated set is not the restore point for going back to the
   previous release: that is the first run's step-1 set, whose manifest's
   `image` names the previous release; check that one with that image and
   restore it instead. **A half-migrated set itself can't be restored,** by
   these steps or by `pk-restore`: choose the one from before the update
   ([#3871](https://github.com/epiphany40223/parishkit/issues/3871)). If you
   need that very set, stop here, before anything is moved, and ask for help.
   A set taken before the manifest recorded its migrations
   needs its decrypted dump as well: add `--dump /set/database.pgdump`.
   Exit 2 is a refusal and says why. The report also lists `not_in_backup`
   (migrations the image has and the set lacks) and `unknown_to_image`
   (migrations the set has and the image lacks). Keep it with the restore
   notes.

   Four more checks, as `pk-restore` makes them. They change nothing:

   - **The files arrived whole.** `sha256sum database.pgdump files.tar` on
     the host must print the two `plaintext_sha256` values that
     `grep plaintext_sha256 manifest.json` shows (the database's first).
   - **This is the right deployment** (not on a replacement host, whose
     database is empty). It prints one line, `parishkit-stewardship:UUID`,
     a `|` and the database's size. The UUID must be the one kept with the
     deployment YAML:

     ```sh
     docker compose ... exec -T postgres psql --username pk_stewardship_operator \
       --dbname DATABASE_NAME -At -c "SELECT shobj_description(oid, 'pg_database'),
       pg_size_pretty(pg_database_size(oid))
       FROM pg_database WHERE datname = current_database()" </dev/null
     ```

   - **There is room.** `df -h RUNTIME_ROOT RUNTIME_ROOT/run/persistent/postgresql`
     must show free space for `files.tar` on the first and, on the second
     (PostgreSQL's store), for 11 times `database.pgdump` and twice the
     database's size, with 1 GB more on each. If both are one disk, add them
     up. On a replacement host count 31 times `database.pgdump` and no
     database, and name the disk that the store will be on.
   - **The image knows the deployment YAML, and what it can do.** The first
     command must succeed; if not, see step 7 about a field that the release
     does not know. The second prints which of five commands the image has.
     Write them down: steps 6, 7 and 8 say what to do when one is missing.

     ```sh
     docker pull IMAGE
     "${offline[@]}" \
       --mount type=bind,source=DEPLOYMENT_YAML,target=/run/operator.yaml,readonly \
       IMAGE validate-deployment --config /run/operator.yaml
     "${offline[@]}" IMAGE --help |
       grep -oE 'uploader-password-check|hba-check|database-sources|revoke-automation-sessions|restore-begin' |
       sort -u
     ```

   Also compare the PostgreSQL version that IMAGE pins with the one that
   runs, as the deployment runbook's
   [Service images](stewardship-deployment-runbook.md#service-images-3126)
   says under *By hand*. With another major version, stop: it cannot open
   this database.
3. **Replacement host only: prepare it.** Never run `provision-runtime`
   here: it would generate new passwords that the restored roles and files
   do not have. Bring the operator's deployment YAML and the deployment UUID,
   both kept off the host with the private key (see [the key](#the-key)):
   `retarget-image` rebuilds its
   plan from that YAML and refuses unless everything but the image matches
   the restored record, and the rendered documents hold absolute host paths.
   So use the same runtime root path, the same path overrides and the same
   bind-source layout as the lost host. Create the runtime root as
   [Storage and identities](stewardship-runtime.md#storage-and-identities)
   says, then create, owned by `10001:10001` with mode `0700`, the
   directories that are not in the set: `backups`, `cache`, `logs`,
   `reports`, `run`, `run/persistent`, and under it `caddy`,
   `caddy/config`, `caddy/data`, `postgresql` and `valkey`. Create
   `run/startup.lock`, owned by `10001:10001` with mode `0600`, containing
   exactly the line `parishkit-stewardship-startup-v1`. Pull the image the
   backup was taken under by its complete digest reference, the manifest's
   `image` (for a set taken before the manifest recorded it, the one in the
   operators' notes), `docker pull IMAGE@sha256:DIGEST` (no registry login:
   the package is public): the Compose files
   that name it come back only in step 4. For a real replacement, point the public
   origin's DNS at this host (`caddy` obtains a new certificate; its store is
   not backed up); a drill host stays off the public DNS.
4. **Restore the files, whole.** The archive holds the `config`,
   `credentials` and `media` trees, named by tree rather than by host path,
   and the provisioning record `.stewardship-provisioned.json`. Restore all of
   them from the same set, never only the files that are missing: a
   configuration or credential changed after the backup no longer matches the
   restored database, and the services refuse to start against it. Do it in
   this order:

   - Extract the archive into `STAGING_DIRECTORY`, a new folder in the runtime
     root, such as `/opt/parishkit/by-hand-staging`. `sync` puts it on the
     disk, so that a power cut cannot leave the files you move empty:

     ```sh
     install -d -m 0700 STAGING_DIRECTORY
     tar -xpf files.tar -C STAGING_DIRECTORY
     chown -R 10001:10001 STAGING_DIRECTORY
     sync -f STAGING_DIRECTORY
     ```

   - Choose one `DATE` for all four, as `date -u +%Y%m%dT%H%M%SZ` prints it.
     Take `config`, `credentials`, `run/persistent/media` and
     `.stewardship-provisioned.json` of the runtime root one after the other.
     Move the current one aside, to its own name with `.pre-restore-DATE`
     added (`config.pre-restore-DATE`), then the set's from
     `STAGING_DIRECTORY` (where `media` is at the top) to the old name. Never
     delete the old one, and never move onto a name that exists, which would
     nest one tree in the other. A replacement host has nothing to move
     aside. At the end run `sync`.
   - **If you stop in the middle,** do not extract again:
     `ls -A STAGING_DIRECTORY` shows what is still to be moved in. Where the
     name with `.pre-restore-DATE` exists already, the old one is aside: do
     not move that name aside again.

   The archive records owner-only modes (`0700` directories, `0600` files).
   Check that `media/branding` and `media/hosted-files` came back that way
   too: the service serves a logo or hosted file only when it owns it with
   mode `0600`, and shows any other as missing.

   **Then keep the host's own password file for the off-site uploader** (not
   on a replacement host, which has none). *Not tried by hand.* A set from
   before the uploader's login has no such file, but the login stays in the
   database server, so without the host's file step 7 refuses or the
   off-site copies fail. Where `postgres.password_files` in the deployment
   YAML moves the file out of the credentials tree, step 4 did not move it:
   skip this. If you stop in this part, repeat only this part, never the
   moves. Look, which shows names and modes only:

   ```sh
   ls -ld RUNTIME_ROOT/credentials RUNTIME_ROOT/credentials/database \
     RUNTIME_ROOT/credentials/database/backup-uploader
   ls -ld RUNTIME_ROOT/credentials.pre-restore-* \
     RUNTIME_ROOT/credentials.pre-restore-*/database \
     RUNTIME_ROOT/credentials.pre-restore-*/database/backup-uploader
   ```

   - **The first `ls` shows the file:** leave it, and go on.
   - **Only the second shows it:** copy it, as below, from `MOVED_TREE`, the
     newest tree that has it, by the date in its name. A newer tree without
     it can be a set's own, moved aside when a restore was tried twice.
   - **Neither shows it:** go on. Step 7 makes one if the image needs it.

   Copy only when each line of `ls` starts with `d` (the directories) or `-`
   (the file). One that starts with `l` is a link: stop and find out why. The
   copy changes nothing else, and `cp -n` never replaces a file:

   ```sh
   cp -n MOVED_TREE/database/backup-uploader \
     RUNTIME_ROOT/credentials/database/backup-uploader
   chown 10001:10001 RUNTIME_ROOT/credentials/database/backup-uploader
   chmod 0600 RUNTIME_ROOT/credentials/database/backup-uploader
   ```

   **To go back to the old site instead** (*not tried by hand*; not on a
   replacement host): only while step 6 has not loaded the set, which its check
   tells. Once it has, the old files no longer fit the database, and the site
   could send emails again. Move each of the four that came from the set to a
   name with `.not-used-DATE` added, move its `.pre-restore-DATE` back, start
   `web`, then `caddy`, then the other services with
   `docker compose ... up --detach --wait`, and put the cron lines of step 1
   back.

5. **Replacement host only: roles.** Start `postgres` and `valkey`, then
   make the roles, with the deployment's UUID:

   ```sh
   docker compose ... up --detach --wait postgres valkey
   docker compose ... run --rm database-provision database-roles \
     --config PROVISION_CONFIG --confirm-deployment UUID
   ```

   It creates the roles with the restored
   password files on the new, empty database. If you repeat this step and an
   older image refuses because the roles are there, go on with step 6.
6. **Restore the database.** Replace the application schema's whole
   contents in one transaction, as the cluster's operator login, inside the
   database container. That transaction needs `max_locks_per_transaction`
   512 (#2625): run the `SHOW` from before step 1 again. On the same host
   that check already made it 512. Below 512 here, raise it with `ALTER
   SYSTEM SET max_locks_per_transaction = 512` and `docker compose ...
   restart postgres`, never with `up --detach --wait postgres`: that
   recreates `postgres` from the set's Compose file, which step 4 put in
   place and which, for a set from before #2625, renders no setting. On a
   replacement or drill host, a set from before #2625 runs at the default
   64, since step 5 started `postgres` from that file. The load into its
   empty database needs about 7,000 of the 8,704 entries 64 gives, so it
   fits for now, but raise it before the load all the same. Then copy the
   dump in and convert it to SQL, so a damaged or truncated dump fails
   before anything changes. The folder is on the disk, in the PostgreSQL
   store beside its data, because the container's `/tmp` is memory and may be
   too small. If `mkdir` says that the folder exists, an earlier try left it:
   see below that no load still runs, delete the folder with the `rm` below,
   then start here again:

   ```sh
   docker compose ... exec -T postgres mkdir -m 0700 /var/lib/postgresql/pk-restore-by-hand </dev/null
   docker compose ... exec -T postgres sh -c \
     'umask 077 && cat > /var/lib/postgresql/pk-restore-by-hand/restore.pgdump' < database.pgdump
   docker compose ... exec -T postgres pg_restore \
     --file=/var/lib/postgresql/pk-restore-by-hand/restore.sql \
     /var/lib/postgresql/pk-restore-by-hand/restore.pgdump </dev/null
   ```

   Only when all three succeed, write the two short files that go before and
   after the dump's SQL. The second marks the database as this set, freshly
   loaded, exactly as `pk-restore` does. The check below, step 7's
   `database-grants` and the installer read that mark. `MANIFEST_SHA256` is the
   SHA-256 of `manifest.json` from step 2, 64 characters. **If step 2 showed
   that the image has no `restore-begin`,** write `by-hand` for `pk-restore` in
   the mark, here and in the check: with `pk-restore`, the installer would wait
   for good for a review that such a set cannot have:

   ```sh
   docker compose ... exec -T postgres sh -c 'printf "%s\n" \
     "SET client_min_messages = warning;" \
     "DROP SCHEMA public CASCADE;" "CREATE SCHEMA public;" \
     "GRANT USAGE ON SCHEMA public TO PUBLIC;" \
     > /var/lib/postgresql/pk-restore-by-hand/prefix.sql' </dev/null
   printf "COMMENT ON SCHEMA public IS '%s';\n" "pk-restore:SET_NAME:MANIFEST_SHA256" |
     docker compose ... exec -T postgres sh -c \
       'cat > /var/lib/postgresql/pk-restore-by-hand/suffix.sql'
   ```

   **The next command replaces the database's contents.** It does so in one
   transaction, so it either loads the whole set or changes nothing. A good
   load prints nothing.

   ```sh
   docker compose ... exec -T -e PGAPPNAME=pk-restore-by-hand postgres \
     psql --username pk_stewardship_operator \
     --dbname DATABASE_NAME --single-transaction -v ON_ERROR_STOP=1 --quiet \
     --output=/dev/null \
     -f /var/lib/postgresql/pk-restore-by-hand/prefix.sql \
     -f /var/lib/postgresql/pk-restore-by-hand/restore.sql \
     -f /var/lib/postgresql/pk-restore-by-hand/suffix.sql </dev/null
   ```

   **Then find out whether it loaded,** always in this order. First see that
   the load has ended. If you pressed Ctrl-C or the connection was lost, it
   still runs in the container, and could finish later:

   ```sh
   docker compose ... exec -T postgres psql --username pk_stewardship_operator \
     --dbname DATABASE_NAME -At -c "SELECT pid, state, now() - xact_start
     FROM pg_stat_activity WHERE application_name = 'pk-restore-by-hand'" </dev/null
   ```

   No line: it has ended. A line is the load, and starts with its number: wait
   and look again, or, to give it up, end it. `LOAD_PID` is that number. The
   command ends only a session that has both the number and the load's name,
   which neither your own nor any service's has, and says `t`:

   ```sh
   docker compose ... exec -T postgres psql --username pk_stewardship_operator \
     --dbname DATABASE_NAME -At -c "SELECT pg_terminate_backend(pid, 60000)
     FROM pg_stat_activity WHERE pid = LOAD_PID
     AND application_name = 'pk-restore-by-hand'" </dev/null
   ```

   Look again. Only when there is no line, read the mark, and count the
   backups since the set, which a fresh load does not have:

   ```sh
   docker compose ... exec -T postgres psql --username pk_stewardship_operator \
     --dbname DATABASE_NAME -At -c "SELECT
     obj_description('public'::regnamespace, 'pg_namespace'), count(*)
     FROM stewardship_backup_run WHERE to_char(started_at AT TIME ZONE 'UTC',
     'YYYYMMDD\"T\"HH24MISS\"Z\"') >= 'SET_NAME'" </dev/null
   ```

   - **`pk-restore:SET_NAME:MANIFEST_SHA256|0`, with your values, and the load
     printed no error:** the set is loaded. Go on.
   - **Anything else, also an error:** it is not loaded, or the mark was
     mistyped. Do not go on to step 7. Delete the folder, as below, mend the
     cause and start step 6 again.

   In both cases delete the folder now: it holds every
   Family's data in plain form. Type the path exactly, because the live data
   is in the folder beside it:

   ```sh
   docker compose ... exec -T postgres rm -r /var/lib/postgresql/pk-restore-by-hand </dev/null
   ```

   Never pipe `pg_restore` straight into `psql`: if `pg_restore` fails
   mid-stream, `psql` still commits the empty schema and reports success.
   Emptying the schema first removes objects a later release added (the
   rollback after a schema change), which a plain `pg_restore --clean` would
   leave behind. Keep the deployment's database itself: never drop and
   recreate it, because its provisioning marker and database-level
   privileges belong to the database, not to the dump. The dump carries every
   owner and privilege, including the schema's owner, so no `migration`
   step follows. It holds no login, which is why step 7 runs
   `database-grants`.

   Once the set is loaded, mark every restored backup request as expired, so request mode never runs a request from before the restore
   (finished as of its own creation, which System health words as
   cancelled by a restore):

   ```sh
   docker compose ... exec -T postgres psql --username pk_stewardship_operator \
     --dbname DATABASE_NAME -v ON_ERROR_STOP=1 -c "UPDATE stewardship_backup_request
     SET state='expired', claimed_at=NULL, finished_at=created_at
     WHERE state IN ('waiting','running')" </dev/null
   ```

   A set taken under a release without backup requests has no such table,
   and the command reports that the relation does not exist; skip it then.
   Then delete the example Families of a refused large ParishSoft change
   the set holds (a few Family names and DUIDs that System health shows
   while a refusal is current; see
   [Accepting a large ParishSoft change](stewardship-launch-runbooks.md#accepting-a-large-parishsoft-change)).
   The page already hides any whose refusal is no longer current, and the
   worker's hourly maintenance deletes them once the site is released, so
   this only removes them sooner:

   ```sh
   docker compose ... exec -T postgres psql --username pk_stewardship_operator \
     --dbname DATABASE_NAME -v ON_ERROR_STOP=1 -c "DELETE FROM stewardship_source_drop_example" </dev/null
   ```

   A set taken under a release without example Families has no such table;
   skip it then.
   Last, collect the statistics. Neither the load above nor `pk-restore`
   does, and a freshly loaded database has none, so large lists can be slow
   until PostgreSQL's autovacuum does it by itself. `pk_stewardship_operator`
   is a superuser, so it may analyze every table. It prints `ANALYZE`. If it
   fails, go on: only speed depends on it:

   ```sh
   docker compose ... exec -T postgres psql --username pk_stewardship_operator \
     --dbname DATABASE_NAME -v ON_ERROR_STOP=1 -c "ANALYZE" </dev/null
   ```

7. **Point at the set's image.** Nothing in this step deletes data, and all
   of it is safe to repeat: after a failure, mend the cause and start step 7
   again from its first command. Run `retarget-image` back to the image the
   backup was taken under, in that image, then `pull`.

   ```sh
   "${offline[@]}" --mount type=bind,source=RUNTIME_ROOT,target=RUNTIME_ROOT \
     --mount type=bind,source=DEPLOYMENT_YAML,target=/run/operator.yaml,readonly \
     IMAGE retarget-image --config /run/operator.yaml --image IMAGE
   docker compose ... pull
   ```

   The manifest's
   `image` is its complete reference and `application_version` its release;
   for a set taken before the manifest recorded the image, the operators'
   notes have its digest. The deployment YAML is not in the set, and must
   be readable by the container's user (mode 0644, as Production keeps it;
   `pk-restore` refuses plainly otherwise). If it names a field that
   release does not know, `retarget-image` refuses with no cause, so
   remove such a field first, as the deployment runbook's
   [rollback](stewardship-deployment-runbook.md#rollback) says.

   **Then make PostgreSQL and Valkey again,** with the networks, settings and
   source rules just written. (`pk-restore` does this
   only when the networks or PostgreSQL's command differ, and otherwise
   reloads the rules. By hand it is simpler and as safe to do it always.
   PostgreSQL reads the rules when it starts, so no reload is needed.) First
   see that nothing else of the project runs; this must name only `postgres`
   and `valkey`:

   ```sh
   docker compose ... ps --status running
   docker ps --filter label=com.docker.compose.project=PROJECT
   ```

   If it names a one-off container (one with `run` in its name), wait until
   it has ended
   ([how long it may take](stewardship-deployment-runbook.md#a-one-off-container-that-does-not-end)).
   If it names another service, step 1 missed it: stop it, as there. Then, one
   command at a time:

   ```sh
   docker compose ... down --remove-orphans
   docker network ls --filter label=com.docker.compose.project=PROJECT
   docker compose ... up --detach --wait postgres valkey
   ```

   `down` removes the project's containers and networks, not its data, which
   is in the runtime root. Add no other option to it, `--volumes` (`-v`)
   least of all. The second must list no network; remove one that a newer
   release left with `docker network rm NAME`. If `postgres` does not start,
   read `docker compose ... logs postgres`. If only `valkey` does not, the set's
   release may be too old for its files: see Valkey under the deployment
   runbook's [Rollback](stewardship-deployment-runbook.md#rollback).

   **Check that the source rules are in force,** if the image has
   `hba-check`. The answer must be `t`:

   ```sh
   "${offline[@]}" \
     --mount type=bind,source=RUNTIME_ROOT,target=RUNTIME_ROOT,readonly \
     --mount type=bind,source=DEPLOYMENT_YAML,target=/run/operator.yaml,readonly \
     IMAGE hba-check --config /run/operator.yaml > /root/hba-check.sql
   docker compose ... exec -T -e PGOPTIONS='-c default_transaction_read_only=on' \
     postgres psql --username pk_stewardship_operator --dbname DATABASE_NAME \
     -At -v ON_ERROR_STOP=1 -v since=-infinity < /root/hba-check.sql
   ```

   Any other answer names what is wrong
   ([the list](stewardship-deployment-runbook.md#database-connection-sources-2111)).
   Do not go on until it is `t`.

   **Then give the logins their rights,** if the image has
   `uploader-password-check` (an older one needs no `database-grants` here).
   CI runs this command on a restored set. It makes the uploader's login if
   the database server has none, and otherwise checks its password against
   the file. It removes nothing:

   ```sh
   docker compose ... run --rm database-provision database-grants \
     --config PROVISION_CONFIG --confirm-deployment UUID --after-restore SET_NAME
   ```

   It must print `"after_restore": "SET_NAME"`. Never leave out
   `--after-restore`: without it the command asks for a backup of the last 24
   hours, which a restored database does not have. Its refusals:

   - "needs the database pk-restore just loaded from that set": the mark is
     missing or mistyped. Do step 6 again.
   - The uploader's password file does not match the stored password:
     do only steps 4 and 5 of the
     [lost-file recovery](#uploader-lost-file-recovery), then this step 7
     again from its first command.
   - "Existing database role differs": a set from v1.28.0 or earlier, whose
     old connection limits (above, before step 1) were not put back.

   Then give
   that image its own static files, on every host (a replacement host has
   no `cache/static` yet, so it starts at the empty one). First move any current `cache/static` aside under a name that does not
   exist yet (moving onto an existing directory nests the tree). Then either
   put back the tree an upgrade kept for the set's release, or create an
   empty `cache/static` owned by `10001:10001` with mode `0700` and run
   `collect-static` into it in the set's image, as the deployment runbook's
   [upgrade](stewardship-deployment-runbook.md#upgrade) does:

   ```sh
   install -d -m 0700 -o 10001 -g 10001 RUNTIME_ROOT/cache/static
   "${offline[@]}" \
     --mount type=bind,source=RUNTIME_ROOT/cache/static,target=RUNTIME_ROOT/cache/static \
     IMAGE collect-static --destination RUNTIME_ROOT/cache/static
   ```

   The static
   tree is not in the set, and a newer release's scripts must not be served
   with the restored release's pages. Then, with every online service still
   stopped, end every Admin automation session the restored database holds,
   since their session files survive on the host:

   ```sh
   docker compose ... run --rm admin-recovery revoke-automation-sessions \
     --config RECOVERY_CONFIG --reason restore
   ```

   (See the [Admin automation guide](stewardship-admin-automation.md#restore-and-ending-every-session)).
   A set taken under a release without automation sessions has none, and
   its image has no such command; skip it then. Then
   [check the host's clock](#check-the-hosts-clock): if it is ahead now and
   corrected later, nobody can sign in for that long. Then close the site for
   review, giving the set's name (its directory, the backup's start in UTC):

   ```sh
   docker compose ... run --rm admin-recovery restore-begin \
     --config RECOVERY_CONFIG --backup-at SET_NAME
   ```

   It prints the review's id. Families cannot sign in and no Family email is
   sent until an Administrator releases the site in step 8; no Family code or
   link changes. It also ends every Admin and Family session and unfinished
   Google sign-in the restored database holds, so everyone signs in again
   ([#3727](https://github.com/epiphany40223/parishkit/issues/3727)). An
   older set's image does not: before step 8, see
   [the limitations](#restore-limitations-in-v1). On a disposable
   drill host `restore-begin` changes only that host's
   copy and keeps Family sign-in and Family mail closed there, so
   [`pk-restore --drill`](#scripted-replacement-and-drill-restore) runs it
   too. Re-running it for
   the same set while its review is open (after a restart, say) changes
   nothing and reports the open review (#799). A set taken under a release
   without the restore review has no such command; follow
   [the limitations](#restore-limitations-in-v1) instead.
8. **Start web alone and review.** First recreate `valkey`, on every host:
   `docker compose ... up --detach --wait --force-recreate --no-deps valkey`.
   Valkey reads its password list (`credentials/valkey/server.acl`) only
   when it starts. On the deployment's own host it has run since step 1 on
   the list from before step 4, and starting `web` does not recreate it, so
   when the set's passwords differ, `web` and the background services fail
   to sign in to it (#2631). Nothing is connected to it now (every service
   that signs in to it is stopped), and the recreate keeps its data. On a
   replacement or drill host, step 5 started it after step 4, so there it
   only restarts. `postgres` needs no restart: it reads its password file
   only when it first initializes an empty store.
   **Disposable drill host: start `web` alone, stop
   after web's health check and go straight to step 10.** Starting the
   installers there would let the Google Workspace installer answer pending
   **Test access** checks, which write into the live Drive folder. Otherwise,
   start `web` and `caddy` only, and run the health command. It may fail a few
   times while `web` starts; try it for a minute:

   ```sh
   docker compose ... up --detach --wait web caddy
   docker compose ... exec -T web pk-stewardship health --config WEB_CONFIG
   ```

   **Then check the database sources,** if the image has `database-sources`
   (leave out the third command if it has no `uploader-password-check`).
   They change nothing, and each must say `database sources match the rendered
   rules`:

   ```sh
   docker compose ... exec -T web pk-stewardship database-sources --config WEB_CONFIG </dev/null
   docker compose ... run --rm -T admin-recovery database-sources --config RECOVERY_CONFIG </dev/null
   docker compose ... run --rm -T backup-uploader database-sources --config UPLOADER_CONFIG </dev/null
   ```

   If one says anything else, `web` may stay up, but do not release the review
   until that is mended. An
   Administrator signs in and lands on the **Restore review** page. This is
   done in a browser: `pk-admin` has no session until one is paired after
   the release. There they find the emails that may have gone out, compare
   each send with the mail provider's own sent log for the time since the
   backup, and choose "Assume these were sent" or "Send these again" for
   each. A send that was part way through needs care: see
   [a backup taken in the middle of a send](#restore-limitations-in-v1).
   Then they release the site, which opens it again as restored; emails
   nobody decided on stay held and are not sent. In Testing, or when no email
   needs a hold, there is nothing to decide in the review, only the site to
   release. Critical problems show only after the release. Only then, start
   `scheduler`, `worker`, `mail-dispatch`, `config-installer` and the
   credential installers, but only those that `docker compose ... config
   --services` lists: [nine](stewardship-credential-installers.md#which-installers-run)
   are not started, unless the set is from a release that still did.
   **A restore also undoes every configuration change made after the
   set.** Step 4 puts back the set's configuration and credentials, so a
   change made in the portal later is gone. For example, after a backup
   key was set on the portal's **Backup encryption key** page, the next
   backup seals to the key the restored deployment names (here the
   installed key file's) again, not to that later key. Before step 9,
   check the **Integrations** page, and make again any later change that
   must stay.
   **On a new server, install new releases with the
   [scripted upgrade](stewardship-deployment-runbook.md#scripted-upgrade).**
   A backup set holds neither the updater nor its state, and without that
   state the updater refuses to run. *(Later release: one whose
   `--record-running` takes `--root` can record a restored site.)*
   **Where the updater works, choose again when it updates.** The
   [update policy](stewardship-deployment-runbook.md#the-update-policy) is not
   in a backup set. Without its file, an updater whose timer is on installs
   new releases by the default, every night, even if updates were turned off
   or held on the old server. So write the file again before you turn that
   timer on, or at once if the installer turned it on.
   **Check the Users page too, right after the release** (during the review,
   only the Restore review page opens): anyone removed, or given a lower
   role, after the set was made has their old access again. Remove them, or
   lower their role, again at once.
9. **Take a fresh backup.** Never on a disposable drill host: skip this
   step there (see the warning under [Restore drill](#restore-drill)). On the
   deployment's own host, run the backup at once, then re-enable the backup,
   uploader and off-host copy cron jobs. The backup records a new run, which later
   upgrade admissions require, and captures the restored state.
10. **Delete the decrypted copies.** Once the review in step 8 is complete,
    securely delete `database.pgdump`, `files.tar` and the staging directory
    on the host and on the machine that holds the private key, and any
    `pk-restore-*` directory left in the PostgreSQL store
    (`run/persistent/postgresql` by default) by step 6 or by an interrupted
    [scripted restore](#scripted-same-host-restore), which deletes them on
    its next run too. A scripted restore that was killed also leaves a hidden
    folder in the runtime root: `.restore-dump.*` when it was in its checks,
    `.restore-staging.*` in step 4. Its next run deletes that too, or says why
    it left one alone. When no restore is running, this must print nothing;
    delete what it prints as well:

    ```sh
    sudo find RUNTIME_ROOT/ -maxdepth 1 \( -name '.restore-staging*' -o -name '.restore-dump*' \)
    ```

    A `pk-restore` from before
    [#3983](https://github.com/epiphany40223/parishkit/issues/3983) that was
    killed in its checks left its copy in the temporary folder instead, and no
    run deletes that one. If one ever was, this names each folder to delete
    (if that run had `TMPDIR` set, put that folder in both places of `/tmp`):

    ```sh
    sudo find /tmp -mindepth 2 -maxdepth 2 -path '/tmp/tmp.*/database.pgdump' -printf '%h\n'
    ```

    They all hold every Family's data and every credential in plain form; the
    sealed set off the host is the copy to keep. Keep the moved-aside trees
    only until the restored deployment is accepted, then delete them the same
    way.

### Check the host's clock

`restore-begin` records the time, and the site then refuses every Family
session and Google sign-in that began before it
([#3727](https://github.com/epiphany40223/parishkit/issues/3727)). So check
the clock just before that command, or before `pk-restore run`, above all on
a new host:

```sh
timedatectl
date -u
```

`timedatectl` must say `System clock synchronized: yes`, and `date -u` must
agree with another clock you trust. If either is wrong, repair the host's
time synchronization (`sudo timedatectl set-ntp true` turns it on where the
host has a time service), check again, and only then go on.

If the clock was wrong when `restore-begin` ran:

- **It was ahead.** Once it is corrected, each new Google sign-in ends with
  "Sign-in didn't finish", and a Family's code or link leads back to the code
  page, until the recorded time has passed. Correct the clock and wait until
  then; nothing is lost, and sign-in works again by itself. This prints the
  recorded time:

  ```sh
  docker compose ... exec -T postgres psql --username pk_stewardship_operator \
    --dbname DATABASE_NAME -c "SELECT max(created_at)
    FROM stewardship_runtime_transition WHERE action='restore_begin'" </dev/null
  ```

- **It was behind.** `restore-begin` refuses a set dated later than the clock.
  Correct the clock and run it again (with `pk-restore`, `--from 7`).

### Getting `pk-restore`

`pk-restore` is not part of the site: a server has it only in a checkout of
the ParishKit repository. It is one file that needs no other, so you can fetch
it alone, without `git`. Take the **newest** release's, whatever release the
site ran or the set is from: it restores with the set's own release, and an
older copy lacks later corrections.

1. Find the newest release whose name starts with `stewardship-v` among
   [the releases](https://github.com/epiphany40223/parishkit/releases). Below,
   put its number in place of `X.Y.Z`.
2. The file is not among the release's signed files, but one that is tells
   which commit the release was built from. On your own computer, with the
   [GitHub CLI](https://cli.github.com/) signed in, in an empty folder:

   ```sh
   gh release download stewardship-vX.Y.Z --repo epiphany40223/parishkit --pattern release.json
   gh attestation verify release.json --repo epiphany40223/parishkit --signer-workflow epiphany40223/parishkit/.github/workflows/release.yml --source-ref refs/tags/stewardship-vX.Y.Z --format json --jq '.[0].verificationResult.signature.certificate.sourceRepositoryDigest'
   ```

   The second must print one line of 40 letters and digits: that is `COMMIT`.
   If it prints an error, stop and ask for help. (Without the GitHub CLI you
   can use `stewardship-vX.Y.Z` as `COMMIT`, but then nothing has checked
   that the tag is the release's.)
3. On the server, in your own home folder (on the RHEL family, `dnf` in place
   of `apt-get`):

   ```sh
   sudo apt-get install jq curl
   curl -fsSL --proto-redir =https --create-dirs -o parishkit/tools/stewardship-ops/pk-restore https://raw.githubusercontent.com/epiphany40223/parishkit/COMMIT/tools/stewardship-ops/pk-restore
   chmod 700 parishkit/tools/stewardship-ops/pk-restore
   cd parishkit
   sudo tools/stewardship-ops/pk-restore --help
   ```

   The last command must print how to use it, and changes nothing. Run every
   `tools/stewardship-ops/pk-restore` command of this runbook from this
   `parishkit` folder.

A new server also needs [Docker](https://docs.docker.com/engine/install/)
first: Engine 26.0.0 or later (or 25.0.5 or a later 25), and Compose 2.24.0 or
later. *Not tried by hand on a server; step 2 was tried with
stewardship-v1.59.0.*

### Scripted same-host restore

On the deployment's own host (a rollback to a set, or the same-host drill
on the validation deployment),
[`tools/stewardship-ops/pk-restore`](../../tools/stewardship-ops/pk-restore)
runs steps 1, 2's check, 4, 6, 7 and 8 above in order and stops for the
Restore review (#608). It does step 6's two clean-ups, of unfinished
backup requests and example Families, in step 7, so that every resume
repeats them. If they fail it says so and goes on: the site clears both
itself later.
Step 2's opening of the set (on the machine with the key), 9 and 10 stay manual. For a replacement or disposable drill host, see
[Scripted replacement and drill restore](#scripted-replacement-and-drill-restore).
If the server has no ParishKit checkout, first [get the script](#getting-pk-restore).
Run it as root, after copying the decrypted files to the host:

```text
sudo tools/stewardship-ops/pk-restore plan --confirm-deployment UUID \
  --set /opt/parishkit/backups/SET_NAME \
  --database-dump DECRYPTED/database.pgdump --files-tar DECRYPTED/files.tar \
  --project PROJECT
```

Without `--project` it takes `stewardship`, which a site that the installer
made does not have:
[how to find yours](stewardship-deployment-runbook.md#commands-and-generated-paths)
(pk-local's is `parishkit-local`). `plan` needs Docker running and reachable:
it runs one read-only `docker compose ls` (under the same logged time limit
as `run`) and refuses, like `run`, a project that does not exist or whose Compose file
is missing. Pass `--compose FILE` to skip that lookup.

**Before `run`,** [check the host's clock](#check-the-hosts-clock), which
`pk-restore` does not do. For a set of an older release, also read the restored
sign-ins entry of [the limitations](#restore-limitations-in-v1): `run` starts
`web` itself, so any wait comes before it.

**`run` lists the answers that the restore loses.** It says how many Families
submitted since the backup before it asks for the UUID, saves the list for root
in `/root` once the site is stopped, and names the file at its end. If it says
that no list can be made, you can still stop at the question:
[what the file holds and what to do with it](stewardship-answers-after-backup.md).

The UUID is the database's provisioning marker. On the host, read it with
the deployment's `docker compose` prefix (`DATABASE_NAME` as in step 2):

```text
docker compose ... exec -T postgres psql --username pk_stewardship_operator \
  --dbname DATABASE_NAME -At -c "SELECT shobj_description(oid, 'pg_database')
  FROM pg_database WHERE datname = current_database()" </dev/null
```

It prints `parishkit-stewardship:UUID`; the UUID is the part after the
colon. It must equal the UUID kept off the host with the deployment YAML.

`plan` prints the steps and runs nothing; `run` with the same options
does them, after asking for the UUID to be typed again. It reads that
answer from its standard input, a terminal or a pipe alike, and nothing
else from there. Before anything stops, it refuses unless:

- the UUID is the database's provisioning marker;
- the running PostgreSQL's `max_locks_per_transaction` is at least the
  value the deployment's current Compose file renders (#2625; step 6
  checks again with the set's), so the one-transaction load cannot run out
  of lock memory; a refusal names the `up --detach --wait postgres`
  command that recreates it (a file that renders none, from a release
  before #2625, is not checked: check it by hand, as before step 1 of
  [Restore for real](#restore-for-real));
- no crontab (root's, the `sudo` user's, `/etc/crontab`, `/etc/cron.d`) and
  no systemd timer names a backup, `rsync` or `rclone` job (the
  operating system's own `dpkg-db-backup` timer is ignored); the off-site
  uploader's line names `backup-uploader`, so it counts. Scripts in
  `/etc/cron.daily` and its siblings, anacron, `at` jobs, other users'
  crontabs and jobs on other machines are not checked: disable those
  yourself;
- the decrypted files match the manifest, and the manifest's SHA-256 is
  the digest the deployment recorded for the set;
- the archive holds only the restored trees and the record, and each
  tree's destination is on the runtime root's filesystem (a path override
  elsewhere is restored by hand);
- the pulled image (the manifest's `image`, or `--image` for an older set)
  carries its digest, loads the deployment YAML (`validate-deployment`;
  see step 7 for a field that release does not know) and its
  `restore-check` answers `match`;
- there is room for the extracted files, the converted dump and the load
  (about twice the database's size);
- no other `pk-restore` works on the same runtime root: a second one refuses
  at once and changes nothing
  ([When another run holds the lock](#when-another-run-holds-the-lock));
- on a server with the updater, no update runs, and none was cut short
  without being marked failed (deployment runbook,
  [On a server with the updater](stewardship-deployment-runbook.md#on-a-server-with-the-updater),
  whose steps say what to do before and afterwards).

It also collects the image's static files into `cache/static.next` then,
while the site still serves, and deletes plaintext dump copies an earlier
run left in the PostgreSQL store and the folders a killed run left in
the runtime root. For a set from before #608 the checks read a copy of the
decrypted dump, which lies in a folder of its own in the runtime root until
they have, so there must be room for it there too. It moves every replaced
tree, and `cache/static`, aside as `NAME.pre-restore-STAMP`, never deleting
one. It copies the dump into the PostgreSQL store as the database container's own
user, on disk beside the data directory rather than in the container's
memory-backed `/tmp`, converts it, deletes the dump copy, checks the room
again (about twice the database's size, beside the converted SQL), and
deletes the SQL once the load ends. `retarget-image` runs without any bulk
send setting, so the restored deployment renders its image's defaults: the
default bulk send batch, 20, or, in an image from 1.33.0 or earlier
(before #2520 removed the switch), the bulk Family send off unless the
deployment YAML sets `bulk_family_send: true`. Every Docker
call runs under a time limit, and a kill is logged with what, the limit and the
elapsed time; each step is logged to `logs/restore-STAMP.log` as well.
Start it from a terminal (or a terminal multiplexer such as `tmux`), not
under `nohup` or as another script's background job: `run` refuses before
any check when HUP, INT, TERM or CHLD was ignored at its start, since an
interrupt could not then stop a step.

After a failure it names the step to resume at with `--from STEP` (4, 6 or
7; the checks and step 1 always run, and step 7, which `restore-begin` makes
safe to repeat, also covers a failure in step 8). If the run was killed
outright, or the server restarted, it named no step: run it again without
`--from`. It starts over, or refuses and names the step to use. If it died in
step 4, or in checks that copy the dump, an unencrypted copy of the set or its
database is still in the runtime root: the next run names it and removes it.
If you don't run it again, delete that copy as step 10 of
[Restore for real](#restore-for-real) says. After a
restart PostgreSQL may be stopped too: the run then refuses once and prints
the command that starts it, after one that moves `credentials` back if step
4 had moved it aside. Run what it prints, then the same `pk-restore` command
again.

If the run died in step 4 between moving `config` aside and moving the
set's in, there is no `config` left. `--from 4` moves the newest
`config.pre-restore-STAMP` back first. When that may not be the one the
deployment last ran with, it moves nothing, says why and names the `mv` to
run if it is.

A failure or a signal during step 6 stops the copy, conversion or load at
once (including the `pg_restore` inside the container), ends the load's
database session and reports whether the load committed. The proof is the
public schema's
comment, `pk-restore:SET_NAME:MANIFEST_SHA256`, which the load's own
transaction sets last, together with no `stewardship_backup_run` row
started at or after the set's start: the comment stays after a restore and
is copied into later backups, but a fresh load holds no such row. A full
run, `--from 4` and `--from 6` need the set's own row (no restored database
holds it) and the set not loaded; `--from 6` also needs step 4's files in
place; `--from 7` needs the set loaded. A database with neither (an older
restore, or a set the deployment never recorded) is refused: restore it by
hand. On the
[local laptop environment](stewardship-local-environment.md) the image is
the set's local build tag, as a local deploy uses: nothing is pulled and
no digest is checked, and a fake-clock deployment is refused. The script's
header comment lists every option. When it finishes, collect the statistics with
the last command of step 6 of [Restore for real](#restore-for-real), which
the script does not run, then continue with step 8's review and release,
then steps 9 and 10.

PostgreSQL's connection sources (#2111) add two things. In step 7, right
after `retarget-image` and the pull, it compares the database networks the
retargeted Compose file renders, and PostgreSQL's command (#2625), with
what Docker runs; when they differ (a set rendered before the source rules
or before `max_locks_per_transaction`, or a restore with an image from
before them) it removes every container of the project but `caddy` and
the networks `caddy` is not on, never a volume, and starts `postgres` and
`valkey` with the rendered networks and command before any one-off runs,
as the
[deployment runbook](stewardship-deployment-runbook.md#database-connection-sources-2111)
describes for the upgrade; the log says `the database layout changes`.
It does not compare images. Without that full stop, `postgres` stays on the
image it runs, which the next scripted upgrade moves, and step 8 recreates
`valkey` on the rendered one; the full stop starts both on the rendered
images, without the upgrade's
[version checks](stewardship-deployment-runbook.md#service-images-3126), so
restore with an image whose PostgreSQL has the same major version. It
refuses while a one-off container of the project still runs. Leave that
container alone, even where Docker's own line says to stop it, because it may
be a backup or an upload; wait until it has ended (the deployment runbook's
[A one-off container that does not end](stewardship-deployment-runbook.md#a-one-off-container-that-does-not-end)
says how to tell whether it still works), then resume with `--from 7`. When
the refusal said that `postgres and valkey are stopped`, that run first asks
for both to be started and prints the whole command, `docker compose ... up
--detach --wait postgres valkey`. Then,
when the retargeted file renders the source rules, it reloads them and
runs the image's hba check, which must answer `t` before any one-off
connects (the log says `the rendered source rules are in force`); a failure
names the condition (for example `the mounted pg_hba.conf differs from the
rendered one`) and stops the restore in step 7, to be repeated with
`--from 7` once fixed. After web's health check it runs the hba check
again (`the hba check answers t`) and the source check from `web` and from
`admin-recovery`; a difference (the output names the condition, or the
login, the source and the service) fails the run with `web` still up, and
the Restore review waits for a fix.

The [off-site uploader's login](#the-off-site-uploaders-login) (#235) adds
three things for an image that has it (its command list names
`uploader-password-check`); an older image does none of them. Step 4
itself does not look at the image, and prints one of three things.
When the set's credentials tree has no uploader password file (a set from
before the login), the host's own file is copied in from the tree just
moved aside (a regular file, never a link, owner-only), or, on a resumed
run, from the newest other `credentials.pre-restore-*` tree that has one;
the log says `kept the host's off-site uploader password file from PATH`.
When no tree has one, as on a fresh replacement or drill host (nothing was
moved aside), it prints `the set has no off-site uploader password file,
and no moved-aside tree has one`, even when the set's image is from before
the login. That line is harmless with an image from before the login. With an image that has the login and a
set that should have had the file, the same line means step 7 creates the
password (`passwords_created: [backup-uploader]`), as in the lost-file
recovery. When the set carries its own file
(a v1.27.0 set), step 4 keeps it and prints nothing about it. A linked tree
or `database/` directory on either side,
or an existing `backup-uploader.copying`, refuses instead. In step 7,
after the retarget, the full stop and the hba reload, it runs
`database-grants --after-restore SET_NAME`: the restored set's load
evidence (the schema comment above, no later backup row, and no released
restore review of that set) stands in for the recent backup
`database-grants` otherwise requires, so an older set is not refused for
its age, and the result names the set. A `--from 7` resume while the
review is still open passes; once the review is released, the site has
run, and a by-hand `database-grants` needs a recent backup again. It
creates a missing login from the file, or checks an existing one against the
cluster's stored password. In step 8 the source check also runs from the
`backup-uploader` profile. A set restored from before a
[lost-file recovery](#uploader-lost-file-recovery) brings back a file that
no longer matches the login, so step 7 refuses with the services down:
follow that recovery's restore note, then resume with `--from 7`.

#### When another run holds the lock

`pk-restore` refuses with "another pk-restore works on" the runtime root while
another run works there, or what a killed one started is still ending. That
takes up to 11 minutes after a kill in the checks, and about an hour after one
in step 6. See what holds the lock:

```sh
sudo fuser -v RUNTIME_ROOT
```

Let it finish, then run again. Only a run that waits for the UUID to be typed
never ends by itself: one in a forgotten `tmux` window, or whose connection was
lost. The last line of its log, the newest `logs/restore-*.log` but the one of
the run that was refused, is then `Type the deployment UUID to restore set`.
Answer it there, or end it with the PID that `fuser` shows with an `f` under
ACCESS (a line with only a `c` is a shell that stands in that folder):

```sh
sudo kill PID
```

It then cleans up after itself. Never use `kill -9`, which leaves an
unencrypted copy behind, and never end one that is past that question.

### Scripted replacement and drill restore

A new server doesn't have the script: first [get it](#getting-pk-restore).

On a new host, `pk-restore --replacement` also runs steps 3 and 5. With
`--drill`, it runs them on a disposable drill host, stopping after web's
health check. When it finishes, collect the statistics as the
[same-host restore](#scripted-same-host-restore) says. It takes the same
options as that restore, plus
`--manifest-digest`: the manifest SHA-256 from the JSON line the backup
printed, kept off the host. The new host's database cannot hold that set's
row. If no printed line was kept, pass `--manifest-digest unrecorded`; the
log then says that nothing proves where the set came from, and so must the
restore notes. Bring the deployment YAML and the UUID, as step 3 says. The
paths, the database name and the public origin come from the set's own
`config/services/web.yaml`. Its root must be `--runtime-root`, with every
path under it; a set with a path elsewhere, or one provisioned with
`--bind-source-root`, is restored by hand. `--compose` defaults to the
set's `config/services/compose.json`.

**No registry login is needed.** The checks always run `docker pull` (even
with the image already on the host, and also with `--drill`), and since
2026-11-29 the image's GHCR package is public, so a replacement or drill
host pulls it, like Postgres and Valkey from Docker Hub, with no login.
Until then the package was private (a pull without credentials on
2026-11-02 was refused as `unauthorized`), and each run needed a
short-lived `read:packages` login first. A host still holding such a login
should drop it (`sudo docker logout ghcr.io`, then check that
`/root/.docker/config.json` has no `ghcr.io` entry) and the token should be
revoked.

```text
sudo tools/stewardship-ops/pk-restore plan --replacement \
  --manifest-digest MANIFEST_SHA256 --confirm-deployment UUID \
  --set DECRYPTED/SET_NAME --database-dump DECRYPTED/database.pgdump \
  --files-tar DECRYPTED/files.tar --project PROJECT
```

`PROJECT` is the lost server's Compose project
([how to find it](stewardship-deployment-runbook.md#commands-and-generated-paths)).
With `--replacement` or `--drill`, `pk-restore` refuses without `--project`: a
new host has nothing to check the name against.
`--set` names a directory called after the set that holds its
`manifest.json`. Before `run`, make the same two checks as for the
[same-host restore](#scripted-same-host-restore): the host's clock, and the
age of an older release's set. A new host can't list the answers that the
restore loses. If the old server's database still works, and this is no drill,
[make the list there by hand](stewardship-answers-after-backup.md#make-the-list-by-hand)
first.

Before anything changes, it refuses unless:

- **This host holds no deployment.** No container exists of the Compose
  project, or of any project whose Compose file is under the runtime root
  (a project started without `-p` is named `parishkit-stewardship`). The
  PostgreSQL store is absent or empty, and (on a full run) no `config`,
  `credentials`, media tree or provisioning record is there. A live host
  fails all three, Production included. One that has lost only its database
  does too: see
  [The database is gone, the server is not](#the-database-is-gone-the-server-is-not).
- **The UUID is the deployment's.** It must be the id of the set's own
  runtime row, which the image's `pg_restore` reads from the dump with no
  network. Then it is typed again.
- **The manifest's SHA-256 is `--manifest-digest`.**
- **Every other check of the same-host restore passes,** plus
  `database-roles` in the image.

It then:

- **Step 1:** has nothing to stop on a new host.
- **Step 3:** creates the runtime root and its other directories (owned by
  `10001:10001`, mode `0700`) and `run/startup.lock`, then collects the
  static files. It never runs `provision-runtime`.
- **Step 4:** restores the files.
- **Step 5:** starts `postgres` and `valkey` and runs `database-roles`; the
  database's provisioning marker must then be the UUID. A set from before
  #2625 renders no `max_locks_per_transaction`, so its `postgres` runs at
  the default 64 and step 6 checks nothing; the load into the empty
  database needs about 7,000 of the 8,704 entries, which fits. Should
  step 6 fail with `out of shared memory` (the load rolls back), raise it
  with `ALTER SYSTEM SET max_locks_per_transaction = 512` as the operator
  and `docker compose ... restart postgres`, then run again with
  `--from 6`. This step runs the set's own release. One from before #3682
  cannot repeat it once it has made the roles: if `--from 5` fails at
  `database-roles` with an `OperationalError`, run again with `--from 6`.
- **Steps 6 to 8:** as on the same host.

The runtime root and its `logs` directory are created first when missing,
to hold the log and the run's lock. A refusal names them as the only change.
The checks copy the decrypted dump into a folder of its own in the runtime
root, and delete it once they have read it, before the UUID is asked for, so
there must be room for it there. A failure names the step to resume at:
`--from` 4, 5, 6 or 7. A failure in step 3 runs again without `--from`. `--from 5` and
`--from 6` need step 4's provisioning record in place and an empty
application schema (or, for 5, an empty store). `--from 7` needs the set
loaded, as on the same host. A database that holds anything else is refused.
A resume also refuses any container of the project other than `postgres`,
`valkey`, `web` and (not drilling) `caddy`, and any other project's
container from the same root.

**Drill host (`--drill`).** Use it only on a disposable host built fresh
for the drill (see [Restore drill](#restore-drill)). Mark that host as one
before the run, with its own name:

```sh
sudo mkdir -p /etc/parishkit
echo "parishkit-restore-drill-host $(hostname)" | sudo tee /etc/parishkit/restore-drill-host
```

Never create that file anywhere else. It sits outside the runtime root, so
no backup carries it. Then add the `DOCKER-USER` rule from
[Restore drill](#restore-drill) before the run. `--drill` also refuses
when:

- the file is missing, is not owned by root, or names another host;
- this host's name is the set's public origin host;
- that name does not resolve (`getent ahosts`), since the check cannot
  tell then, or resolves to any of this host's addresses (`hostname -I`).

`hostname -I` lists only the interfaces' own addresses. A public address
the provider maps in by NAT, such as a reserved or floating IP, is not
seen, so the address check is a backstop. The drill marker is the guard.

All of the replacement checks above apply as well. Only `postgres`,
`valkey` and `web` are ever created:

- **Step 7** skips `pull`: the image is already there from the checks.
- **Step 8** first recreates `valkey` (on `backend`, an internal network
  only), then creates `web`, disconnects it from every network that is
  not internal (`application-egress`), and checks that only internal
  networks remain and no port is published. Only then does it start `web`, so it has
  no route to a mail provider, Google or ParishSoft. It checks both again
  once `web` runs. A refusal after `web` was created removes it.
- **`restore-begin` still runs.** It closes Family sign-in and holds Family
  mail on this copy.
- **The uploader's source check** (an image with the
  [off-site uploader](#the-off-site-uploaders-login)) runs a short
  `backup-uploader` one-off, which joins `application-egress` and mounts
  the Workspace key like any uploader run. The `DOCKER-USER` rule blocks
  its egress, and it runs only `database-sources`.

`caddy`, the scheduler, the worker, mail-dispatch, the installers and
`backup-worker` are never created. After web's health check, it refuses if
any other container of the project exists. Record the evidence, then go
straight to step 10: destroy the host and its disks.

**Expect a few "waiting for web" lines.** Web's first start after a restore
usually makes `pk-restore` print `waiting for web (try N of 12)` once or
twice before web turns healthy. `pk-restore` polls `pk-stewardship health`
up to 12 times, five seconds apart. Each poll is a fresh process whose probe
waits at most 2 seconds, and on a cold start (first imports, first database
and Valkey connections) the probe can miss that deadline. `pk-restore` keeps
each poll's diagnostics and prints only the progress line while a later poll
can still pass, so no `ERROR` line appears for an ordinary cold start. A slow
host may print several of these lines. It is not a fault if a later poll
passes and the run goes on to check the sources. The fault is a run that
prints the last poll's diagnostics and then `web did not turn healthy`: read
those diagnostics and `docker compose ... logs web`.

**Two sets on one drill host.** Rebuilding the operating system between
sets is the safest reset. The runbook also accepts an in-place wipe of the
same drill host, which needs no console. The order matters: run `docker
compose -p PROJECT -f COMPOSE_FILE down -v --remove-orphans` first, because
it needs the Compose file that the next step removes. If `down` cannot run
(the file is missing, or an earlier run failed), rebuild the operating
system instead. Then remove the runtime root and the set's directory (the
decrypted files, `*.pgdump`, `files.tar`) and every `*pre-restore*` tree,
including `credentials.pre-restore-*` and `config.pre-restore-*`. The
`*pre-restore*` trees must go: step 4 copies the uploader password file
from the newest other moved-aside tree, so a leftover tree would carry the
first set's password file into the second restore. Keep Docker, the images,
the drill marker, the `DOCKER-USER` rule and `/etc/parishkit/` with the
deployment YAML. Check that `docker ps -a`, `docker volume ls` and `docker
network ls` show only the defaults, that no decrypted file remains anywhere
on the root filesystem, and that the rule is still present before the next
run. Use it only on a host that has only ever held drill sets, which you
can check from the drill marker and from `ls /opt/parishkit` showing only
drill artefacts; when in doubt, rebuild. Never use it on a host that ran a
backup job or holds a live deployment's data. The wipe tests restoring from
a set, not host provisioning: with the images kept, the second run did not
exercise step 5's PostgreSQL and Valkey pulls or a fresh install of Docker
and the rule, so the first drill on a new operating system image still
needs a rebuild.

### The database is gone, the server is not

For a server on which everything works but PostgreSQL's files are lost or
damaged. `pk-restore` refuses there in both its ways: one asks the old
database, the other wants a new server. So move the rest of the site aside,
then restore as onto a new server.

You have time: nothing before step 7 deletes anything. Only do not restart the
server before step 2 is done, since that starts PostgreSQL. What was recorded
after the backup set was made is lost.

**Before you start,** open one root shell inside `tmux` (`sudo -i`, `tmux`,
then `bash`) and go to the folder that holds `tools/stewardship-ops` (if there
is none, [get the script](#getting-pk-restore) first). Put your own values in
this block (`DATE` is today's; `UUID`, `SET` and `DIGEST` come in step 3) and
keep a copy. Paste all of it in every new shell and after every change:

```sh
ROOT=/opt/parishkit
PROJECT=THE-PROJECT
DATABASE=stewardship
YAML=/etc/parishkit/stewardship-deployment.yaml
UUID=THE-DEPLOYMENT-UUID
SET=YYYYMMDDTHHMMSSZ
DIGEST=MANIFEST_SHA256
OPENED=/root/opened-set
COMPOSE=$ROOT/config/services/compose.json
STORE=$ROOT/run/persistent/postgresql
ASIDE=$ROOT/database-gone-DATE
NOT_USED=$ROOT/not-used-DATE
FIVE=("$ROOT/config" "$ROOT/credentials" "$ROOT/run/persistent/media" "$STORE" "$ROOT/.stewardship-provisioned.json")
dc=(docker compose -f "$COMPOSE" -p "$PROJECT")
```

`docker compose ls --all` shows the project's name and its Compose file: use
what it shows. If it shows nothing, there are
[other places to look](stewardship-deployment-runbook.md#commands-and-generated-paths).

1. **See whether the database is really gone.** Start nothing yet:

   ```sh
   lsblk --output NAME,SIZE,MOUNTPOINTS
   journalctl -k -p err -n 20 --no-pager
   df -h "$ROOT"
   find "$STORE" ! -type d -print -quit
   ```

   - **A disk that should be mounted is not:** mount it, start the site, and
     leave this page.
   - **The second command shows read or write errors of a disk:** restore onto
     [another server](#scripted-replacement-and-drill-restore) instead.
   - **The disk is full:** make room, start the site, and look again.
   - **`find` prints nothing, or `No such file or directory`:** this is sign 1.
     Start nothing, and go to step 2.

   Only if `find` prints a file's name, start PostgreSQL and ask it whose
   database it has:

   ```sh
   "${dc[@]}" up --detach --wait --wait-timeout 300 postgres
   "${dc[@]}" logs --tail 40 postgres
   "${dc[@]}" exec -T postgres psql --username pk_stewardship_operator --dbname "$DATABASE" -At -c "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = current_database()" </dev/null
   ```

   | Sign | What you see | `pk-restore` says | Start PostgreSQL? |
   | --- | --- | --- | --- |
   | 1. Files lost | `find` prints no file | `postgres is not running`, and `holds no file` | **Never:** it would make a new, empty database there |
   | 2. Files damaged | It does not start, and the log says `PANIC`, `invalid checkpoint record`, `could not open file`, `could not find the database system`, `exists but is not empty` or `is not a valid data directory`. Or it starts, and the log says `invalid page` or `could not read block` | `postgres is not running`, or `cannot read the database` | Not again, and never run `pg_resetwal` |
   | 3. New and empty | It starts, and the last command prints an empty line | `its provisioning marker differs` | Does no harm |

   With one of these signs, go to step 2. Otherwise:

   - **The log ends with `starting up`, `redo in progress` or `not properly
     shut down`:** it is repairing itself. Do not stop it. Look at the log
     again every few minutes, then repeat the last command.
   - **`No space left on device`, `Permission denied`, or a missing file in
     `config` or `credentials`:** mend that instead.
   - **The last command prints `parishkit-stewardship:` and your UUID:** the
     database is there. To go back to a backup, use the
     [same-host restore](#scripted-same-host-restore). If that stops with
     `cannot read`, it is sign 2 after all.
   - **Anything else:** stop, and ask for help.

2. **Turn off what starts by itself, then stop everything.** Run neither the
   installer nor an update until step 7.

   - On a server
     [with the updater](stewardship-deployment-runbook.md#on-a-server-with-the-updater),
     do that section's step 1, but start no update and no `--resume`, whatever
     it says about one that did not finish.
   - Find the scheduled backups and copies, also in the crontab of the user
     you sign in as (`crontab -l -u USER`):

     ```sh
     grep -niE 'backup|rsync|rclone' /etc/crontab /etc/cron.d/*
     crontab -l
     systemctl list-timers --all --no-pager
     ```

     Put a `#` before each such line, with `nano FILE` or `crontab -e`. Turn
     off each such timer with `systemctl disable --now NAME.timer`, but leave
     `dpkg-db-backup`, the system's own. `pk-restore` refuses while one is on,
     so this includes the backups of other programs on this server. Write down
     each one: they stay off until step 7.
   - Repeat this until it prints only its heading:

     ```sh
     docker ps --filter name=backup-worker --filter name=backup-uploader
     ```

   - Remove the containers and networks. The data is not in them. Never add
     `-v`:

     ```sh
     "${dc[@]}" down --remove-orphans
     docker ps --all --filter label=com.docker.compose.project="$PROJECT"
     docker network ls --filter label=com.docker.compose.project="$PROJECT"
     ```

     The last two must print only their heading. If a container with `run` in
     its name is left, wait until it has ended, then remove it with `docker rm
     NAME` and repeat all three.

3. **Choose a set, open it and check it, before anything is moved.** The last
   line of this is the newest set. Put its name in `SET`, but after an update
   that failed in the middle of its migrations the name of the set from before
   them: step 2 of [Restore for real](#restore-for-real) says how to know it.

   ```sh
   ls -d "$ROOT"/backups/*/manifest.json
   ```

   Each backup printed a line with a `manifest_digest`, to be kept off the
   server. `sha256sum "$ROOT/backups/$SET/manifest.json"` must print one of
   those: that one is `DIGEST`. If some were kept and none is the same, do not
   use this set. If none was kept, use `unrecorded`, and say in the restore
   notes that nothing proves where the set came from.

   Then do step 2 of [Restore for real](#restore-for-real), with `OPENED` as
   the new folder for the opened files. Leave out what asks the old database
   (its first query, and "This is the right deployment") and the comparison of
   PostgreSQL versions, and count the room as on a replacement host. If there
   is not enough, delete nothing: ask for help, or restore onto
   [another server](#scripted-replacement-and-drill-restore). **Go on only when
   `restore-check` printed `"result": "match"`** and both files have the right
   SHA-256.

   Last, see that `pk-restore` can take this site. Each command must print what
   the line above it says:

   ```sh
   # Your UUID (this tells you, if you did not keep it):
   jq -r '.deployment' "$ROOT/config/deployment/bootstrap.json"
   # Only paths in /opt/parishkit (your ROOT):
   jq -r '.deployment.paths[]' "$ROOT/config/services/web.yaml"
   # null:
   jq '.bind_source_root' "$ROOT/.stewardship-provisioned.json"
   # 0:
   grep -c 'backup-uploader' "$YAML"
   # One folder, such as / (what step 4 moves is then all on one disk):
   for place in "$ROOT" "${FIVE[@]}"; do findmnt --noheadings --output TARGET --target "$place"; done | sort -u
   # Only with the updater: a release
   jq -r .release /var/lib/parishkit-stewardship/state.json
   # Only with the updater: true, or that there is no such file
   jq .failed /var/lib/parishkit-stewardship/changing
   ```

   If one of the first five differs, ask for help before you move anything:
   step 5 then has to be done by hand. If one of the updater's two differs, an
   update was cut short, and the updater can't settle it without a database. Do
   points 1 to 4 of "missing, damaged or not root's alone" in
   [its section](stewardship-deployment-runbook.md#on-a-server-with-the-updater).
   In step 7, leave its timer off and leave out its steps 5 and 6.

4. **Move five things aside,** into one new folder:

   ```sh
   (
     set -eu
     : "${FIVE:?}" "${ASIDE:?}"
     if [ -e "$ASIDE/complete" ]; then echo "all aside already, nothing moved"; exit; fi
     install -d -m 0700 "$ASIDE"
     for old in "${FIVE[@]}"; do
       new=$ASIDE/${old##*/}
       if [ -e "$old" ] && [ -e "$new" ]; then echo "STOP, in both places: $old"; exit 1; fi
       if [ -e "$old" ]; then mv -T "$old" "$new"; echo "moved: $old"; else echo "not there: $old"; fi
     done
     sync
     touch "$ASIDE/complete"
     echo "all aside"
   )
   ```

   The last line must be `all aside`. `not there` is right for what is moved
   already, and for a PostgreSQL folder that was missing. After any other last
   line, mend what it says and paste the block again, which is always safe. At
   `STOP`, ask for help. Move nothing else, and make no folder in place of the
   five: `pk-restore` does that.

5. **Restore, as onto a new server.** First
   [check the server's clock](#check-the-hosts-clock), and for a set of an
   older release read the restored sign-ins entry of
   [the limitations](#restore-limitations-in-v1). Then:

   ```sh
   restore=(--replacement --manifest-digest "$DIGEST" --confirm-deployment "$UUID"
     --set "$ROOT/backups/$SET" --database-dump "$OPENED/database.pgdump"
     --files-tar "$OPENED/files.tar" --deployment-yaml "$YAML"
     --runtime-root "$ROOT" --project "$PROJECT" --compose "$COMPOSE")
   tools/stewardship-ops/pk-restore plan "${restore[@]}"
   tools/stewardship-ops/pk-restore run "${restore[@]}"
   ```

   `plan` prints `restore set`, your set and `onto a new replacement host`,
   then the steps, and changes nothing. `run` checks, asks for the UUID, and
   does its own steps 3 to 8. It ends with `Restored set`, your set and `web is
   healthy`, and a list of what is next.

   **If it stops,** its last lines say why and how to go on. Mend the cause,
   then run the same `run` line again, with `--from` and the number at its end
   if they name one. Do not repeat steps 1 to 4 of this section. If Valkey does
   not start with a set of an older release, see Valkey under the deployment
   runbook's [Rollback](stewardship-deployment-runbook.md#rollback). If the
   script itself can't run, do steps 3 to 10 of
   [Restore for real](#restore-for-real) by hand, as on a replacement host.

6. **Check, then open the site.** First collect the statistics, with the
   last command of step 6 of [Restore for real](#restore-for-real). Then do
   step 8 of
   [Restore for real](#restore-for-real) from the Restore review on: an
   Administrator settles and releases it. Only after that, start the other
   services:

   ```sh
   "${dc[@]}" up --detach --wait
   "${dc[@]}" ps
   ```

   Every service must be `Up`, and none `unhealthy` or `Restarting`. In the
   portal, compare the Families, the campaign's answers and the users with what
   you know from the time of the set.

7. **Take a backup, then turn the schedules on again.** A backup deletes old
   sets ([Retention](#retention)): if the one you restored is more than a week
   old, first copy its folder to another place.

   ```sh
   "${dc[@]}" run --rm backup-worker
   ```

   It prints one JSON line. Keep its `manifest_digest` off the server. If it
   fails, mend that first. Then take away each `#` that you put in step 2, and
   turn each timer on again with `systemctl enable --now NAME.timer`. With the
   updater, do steps 5 and 6 of
   [its section](stewardship-deployment-runbook.md#on-a-server-with-the-updater).

   Last, delete the opened copies in `OPENED` (of each set you tried), as step
   10 of [Restore for real](#restore-for-real) says. Once the restored site is
   accepted, delete the same way what this lists. It holds every Family's data
   and every credential too:

   ```sh
   find "$ROOT"/ -maxdepth 3 \( -name 'database-gone-*' -o -name 'not-used-*' -o -name '*.pre-restore-*' -o -name '.restore-staging*' -o -name '.restore-dump*' \) -prune
   ```

**To go back,** at any time before the review is released. It undoes step 4, so
you have the broken database again, for somebody who can mend the old files.
First stop everything. If the first command says that there is no such file,
nothing was started. The second must print only its heading:

```sh
"${dc[@]}" down --remove-orphans
docker ps --all --filter label=com.docker.compose.project="$PROJECT"
```

Then move away what the restore made. The last line must be `the places are
free`, or `nothing was restored` if step 4 of this section did not finish. At
`STOP`, choose another `NOT_USED`:

```sh
(
  set -eu
  : "${FIVE:?}" "${ASIDE:?}" "${NOT_USED:?}"
  if [ ! -e "$ASIDE/complete" ]; then echo "nothing was restored"; exit; fi
  install -d -m 0700 "$NOT_USED"
  for old in "${FIVE[@]}"; do
    new=$NOT_USED/${old##*/}
    if [ -e "$old" ] && [ -e "$new" ]; then echo "STOP, in both places: $old"; exit 1; fi
    if [ -e "$old" ]; then mv -T "$old" "$new"; echo "moved: $old"; fi
  done
  sync
  echo "the places are free"
)
```

**To try another set,** stop here. Put new values for `SET`, `DIGEST`, `OPENED`
and `NOT_USED` in your block and paste it. Do step 3 without its last block,
then go on with step 5.

Otherwise put the old ones back. The last line must be `all back`. At `STOP`,
paste the block above first:

```sh
(
  set -eu
  : "${FIVE:?}" "${ASIDE:?}"
  for old in "${FIVE[@]}"; do
    if [ -e "$old" ] && [ -e "$ASIDE/${old##*/}" ]; then echo "STOP, its place is taken: $old"; exit 1; fi
  done
  if [ -e "$ASIDE/complete" ]; then mv -T "$ASIDE/complete" "$ASIDE/undone"; fi
  for old in "${FIVE[@]}"; do
    if [ -e "$ASIDE/${old##*/}" ]; then mv -T "$ASIDE/${old##*/}" "$old"; echo "back: $old"; fi
  done
  sync
  echo "all back"
)
```

If the restore's log says `kept` and a name that begins with
`cache/static.pre-restore-`, also move `cache/static` into `NOT_USED` and that
folder back to `cache/static`. Leave the schedules off until a database works.

### Drill record

The restore drill for [#2329](https://github.com/epiphany40223/parishkit/issues/2329)
passed on 2026-11-02, on a fresh disposable host with `pk-restore run
--drill` from `stewardship-v1.27.0` and both sets downloaded from the
off-site folder. Each manifest SHA-256 matched the digest the backup
printed, each set opened on the key holder's machine with `--network none`
and `restore-check` answered `match` for both. Container egress was
blocked by the `DOCKER-USER` rule throughout.

| Run | Elapsed | Result |
| --- | --- | --- |
| Set from before the uploader (v1.26.0 image) | 4 min 57 s (load 209 s) | pass |
| v1.27.0 set (hand backup after the upgrade) | 5 min 06 s | pass |
| Uploader lost-file recovery, `run --drill --from 7` | 1 min 09 s | pass |

The drill ran `pk-restore` from an interactive session, typing the
deployment UUID at its prompt. A terminal is not required: `pk-restore`
reads the typed UUID from its standard input, and a piped one is
accepted too.

What was checked, for both sets: the drill marker, the manifest digest, the
typed deployment UUID and `restore-check`; the schema comment naming the
set; the hba check answering `t`; the source check from `web` and
`admin-recovery` (and from `backup-uploader` for the v1.27.0 set); web
healthy with no restarts, on internal networks only with no published
port; only `postgres`, `valkey` and `web` created; and all 269 tables' row
counts equal to the dump's, except the rows the restore itself wrote (the
Restore review, audit and status rows). The v1.27.0 set also ran
`database-grants --after-restore` and `uploader-password-check` printed
`match`. The recovery run recreated the uploader login and password file
(`passwords_created: [backup-uploader]`), found the review already open,
and matched again. Only one copy of the key was used.

The drill found four differences, now described above: the registry login
(no longer needed since the package became public on 2026-11-29), step 4's
lines, the one expected `ERROR` line, and the in-place wipe.

## Comparing a set with another release

Fail forward stays the default, and a set is restored with its own image.
Only when the Administrator asks to consider restoring a set onto a
release with a different schema (when `restore-check` reports a mismatch
and the set's own image is not wanted) does the operator compare the two
schemas first. `restore-compare` loads the set into a scratch PostgreSQL
server, migrates a second scratch database with the target image and
copies it through the same dump and load (so both sides print their
definitions alike), and prints what differs. It never connects to the deployment's database, changes
nothing on the host and transforms no data.

Compare only a set whose origin step 2 proved: its `manifest.json` digest
matched the one the deployment recorded, and `backup-open` opened it with a
kept key. The load runs the dump's SQL as the scratch server's superuser,
which can run programs inside that container, so a dump of unknown origin
must never be loaded, even in scratch.

Run it on the machine that holds the decrypted dump from step 2 (never the
deployment's host if you can avoid it, and never with the deployment's
networks attached). The scratch server is the pinned PostgreSQL image on
memory-backed storage, reachable only on an internal network, with only the
capabilities its entrypoint needs to set up its data directory and drop to
its own user:

```sh
docker network create --internal pk-restore-scratch
docker run -d --name pk-restore-scratch-pg --network pk-restore-scratch \
  --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER \
  --cap-add SETGID --cap-add SETUID --security-opt no-new-privileges:true \
  --tmpfs /var/lib/postgresql -e POSTGRES_PASSWORD_FILE=/run/pw \
  --mount type=bind,source=PASSWORD_FILE,target=/run/pw,readonly \
  POSTGRES_IMAGE
docker run --rm --network pk-restore-scratch --user "$(id -u):$(id -g)" \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --mount type=bind,source=OUTPUT_DIRECTORY,target=/out,readonly \
  --mount type=bind,source=PASSWORD_FILE,target=/run/pw,readonly \
  IMAGE restore-compare --dump /out/database.pgdump \
    --scratch-host pk-restore-scratch-pg --scratch-password-file /run/pw \
  > compare-report.json 2> compare-log.jsonl
```

Keep both output files with the restore notes: the report, and the log,
whose timeout lines say what was stopped, its limit and how long it ran.

`POSTGRES_IMAGE` is the PostgreSQL reference the deployment's Compose file
pins, `IMAGE` the target release and `PASSWORD_FILE` a new owner-only file
holding a random password. The command refuses a server that holds any
database but a fresh server's own (so it cannot run against the deployment's
cluster) and a login that is not that server's superuser. It loads the dump
without owners, privileges, subscriptions or publications, in one
transaction, stopping at the first error, within 30 minutes. Each migration
statement may run 10 minutes, each catalog query 1 minute and each row count
5 minutes. A kill at any of these limits is logged with the limit and the
time the step ran, and the comparison is refused.

It prints one JSON report and exits 0 when the schemas are the same, 3 when
they differ and 2 when refused. The report lists the migrations each side
lacks, the tables and columns only in the set or only in the image, the
columns whose type, nullability, default, identity, generated expression or
collation changed, and, under `objects`, for each kind of schema object
(constraints of every kind, indexes, functions by the digest of their full
definition, triggers, row-level security policies and switches, views,
sequences, each table's persistence and storage options, and domains and
enum types) the names only in the set, only in the image, or defined
differently. It ends with row counts for the set's tables that differ.
"Same" means every one of those matches. Not compared: owners and
privileges (`database-grants` sets them on the deployment), schemas other
than `public` (Stewardship has none), extensions, and composite and range
types (the schema defines none). The report holds names, definitions and
counts, never row values.

The two scratch databases are dropped afterwards. `--keep` leaves them (the
report names them) for an operator-supervised session, in which the
operator, or an LLM working with the operator, plans from the report and
experiments there. A kept database is a superuser copy of every Family's
data:

- **An LLM sees only the report and the catalog** (table, column and object
  definitions). It never queries rows or reads values, unless the
  Administrator has explicitly approved that one query beforehand.
- **The operator stays at the keyboard** for the whole session and runs
  every statement.

Anything beyond the comparison is a separate decision:

- **The Administrator approves** any plan that restores a set onto another
  schema, before it touches the deployment.
- **A data transform** runs only against the scratch copy until it is
  proved, and then as an operator-run step, never automatically.
- **Before switching**, the transformed database is verified. Verified
  means both of these:
  - a `pg_dump --format=custom` of it, compared with `restore-compare`
    against the target image on a fresh scratch server, exits 0 (every
    migration, table, column and schema object above matches);
  - on the deployment, after the restore, `web` starts (every service
    refuses a database whose migrations are not exactly its image's, and
    whose history is inconsistent) and `docker compose ... exec -T web
    pk-stewardship health --config WEB_CONFIG` passes.

  A fresh backup follows at once.
- **No Family code, link or credential** is created, replaced or cancelled
  (the hard rule for emailed credentials).

Destroy the scratch server and its network afterwards
(`docker rm -f -v pk-restore-scratch-pg`, `docker network rm
pk-restore-scratch`): it holds the set's data in plain form.

## Restore limitations in v1

A restore returns the deployment to the backup's moment. With the restore
review (`restore-begin` and the Restore review page), the site stays closed
until an Administrator releases it, and no email that may have gone out after
the backup is sent again unless they choose "Send these again". These
limitations remain:

- **Work after the backup is lost.** Submissions, Admin edits and deliveries
  recorded after the backup are not in the restored database. A Family whose
  submission was lost must submit again. Only a
  [list made before the restore](stewardship-answers-after-backup.md) says which
  Families those are; that page also says how the office asks them.
- **A link emailed after the backup may be unknown.** A restore never changes
  a Family's code or link, but a link created after the backup was taken is
  not in the restored database. "Send these again" sends that Family the link
  the backup holds. To keep this window small, run a backup by hand right
  after each large send as well as nightly.
- **An undecided invitation keeps the Family's reminders back.** After
  release, emails nobody decided on stay held, and the Restore review page is
  gone. Home then links to the **Held emails** page (under Mail and Family
  portal), where an Administrator decides them the same way (#757). The
  release preview says how many Families this affects.
- **A backup taken in the middle of a send.** The review decides a whole
  send, not one Family at a time, and the decision is final. "Send these
  again" gives a second copy to every Family that got the email after the
  backup. "Assume these were sent" gives none, but a Family the send never
  reached gets no invitation. If the mail provider's log shows that the send
  finished, assume it was sent. If it did not finish, assume so too when a
  reminder is still to come: it goes to those Families as well, with their
  code and link. Families in the No-reminders WorkGroup get no reminder, so
  give them their code another way, for example by phone. Send again only
  when no reminder is left, or when second copies matter less than missed
  Families.
- **Mid-hand-off emails are not held.** An email the provider was being given
  at the backup is settled on Sent mail after release.
- **A backup taken in Testing.** Restored after go-live, it releases into
  Testing, and the next go-live invites every Family again.
- **Restored sign-ins, with a set of an older release.** A set is restored
  under its own image, and one from before
  [#3727](https://github.com/epiphany40223/parishkit/issues/3727) does not end
  the restored Admin and Family sessions: one that was live in the backup can
  work again. Each ends after an hour without use, so do not start `web` (with
  `pk-restore`, do not start `run`) until two hours after the time in the
  set's name, which is in UTC. A set made longer ago than that needs no wait.
  If you cannot tell whether the set's release has the change, keep to the
  same two hours.

A set taken under a release without the restore review (before migration
0017) cannot be closed for review. Then, at step 8, an Administrator pauses
delivery on the campaign's **Pause and resume mail** page before the
background services start, compares the restored deliveries with the
provider's sent log, and resumes delivery deliberately. Families can sign in
during that review, and mail the provider accepted after the backup can be
sent again.

### When the settings file and the database disagree

**Only for a restored set, before its Restore review is released.** Never on
a running site: there `config-installer` settles an interrupted save itself.

A set made while settings were being saved can hold the new settings beside
a database that still has the old ones active. `web` then refuses to start,
and its log doesn't say why; `pk-restore` stops in step 8 because `web` does
not become healthy. Since v1.56.0 a backup starts again instead
([#3805](https://github.com/epiphany40223/parishkit/issues/3805)), so mostly
older sets need this. The repair makes `active.yaml`, which names the version
of the settings in use, name the one the restored database has active. Never
change the database to match the file: the database may not hold the newer
version.

**Use another set** where a step below says so, or when this one was made
before the site's initial setup was finished. One made some hours earlier or
later is as good a way out when little happened in between.

Work as root, after steps 4 and 6. `ROOT` is the runtime root, and `STAGING`
step 4's private staging directory or, after `pk-restore`, a new directory of
mode `0700`; step 10 deletes it. The settings are in
`ROOT/config/stewardship` unless the deployment YAML sets `paths.authority`.

1. Stop `web` and `caddy` (`docker compose ... stop caddy web`), and leave
   every other online service stopped.
2. Write the `active.yaml` that matches the database. This only reads:

   ```sh
   docker compose ... exec -T postgres psql --username pk_stewardship_operator \
     --dbname DATABASE_NAME -At -v ON_ERROR_STOP=1 -c "SELECT format(
     E'digest: %L\nschema_version: 1\nversion_id: %L', v.digest, v.id)
     FROM stewardship_system_configuration c
     JOIN stewardship_configuration_version v ON v.id = c.active_configuration_id
     WHERE 'yaml_activated' NOT IN (SELECT DISTINCT ON (request_id) state
     FROM stewardship_config_checkpoint ORDER BY request_id, sequence DESC)" \
     </dev/null > STAGING/active.yaml
   ```

   If it prints an error, nothing has changed: fix the cause and run it
   again. If it prints none and the file is empty, use another set: a save
   made by a release before
   [#4091](https://github.com/epiphany40223/parishkit/issues/4091) was too far
   along, and can block every later one after this repair.
3. Compare the two: `cat STAGING/active.yaml
   ROOT/config/stewardship/active.yaml`. Neither holds a secret. If both
   name the same `version_id`, this is not the cause: stop here and change
   nothing.
4. Keep what the save was changing (`OLD_ID` is the `version_id` in
   `STAGING/active.yaml`, `NEW_ID` the other):

   ```sh
   (cd ROOT/config/stewardship && diff OLD_ID.yaml NEW_ID.yaml) > STAGING/settings.diff
   ```

   Use another set if this prints an error (a version is missing) or
   `settings.diff` has a `credential_fingerprint` line (a key was changing).
5. Keep a copy of the old file, then put the new one in its place:

   ```sh
   cp ROOT/config/stewardship/active.yaml STAGING/active.yaml.before
   install -o 10001 -g 10001 -m 0600 STAGING/active.yaml ROOT/config/stewardship/active.yaml
   ```

6. Go on with the restore: by hand, from step 8; with `pk-restore`, run the
   same command again with `--from 7`. If `web` still refuses to start, use
   another set.
7. Right after the release, compare the portal with `settings.diff`, whose
   `>` lines are the new settings. Anyone the save removed, or gave a lower
   role, has [their old access again](#restore-for-real): change that first.
   `config-installer` tries the save again by itself if the database knew of
   it; check that it was applied. Make every other change again.

## Known v1 limitations

- The backup is consistent for the database (one `pg_dump` snapshot) but the
  configuration, credentials and media archive is taken after it, not
  atomically with it; all three change rarely and by operator or Admin
  action. A setting or key saved meanwhile makes the run
  [start again](#the-nightly-backup).
- Off-host copy other than to Google Drive, the escrow workflow and
  automated restore are the operator's by hand; the deferred remainder is
  listed in the launch scope.
- Replacing the key changes only the key new backups are sealed to: sets
  already made are not re-encrypted, and old private keys are the
  operator's to keep and retire by hand.
- The set covers the default locations: the `config`, `credentials` and
  `media` trees and the provisioning record. A deployment that overrides an
  individual credential or password file to a path outside the credentials
  tree must copy that file off the host itself. An authority store outside
  the archived trees is still a valid deployment, but its backup run refuses.
- The sealed files are anonymous encryption to the public key: they prove
  they were not altered, not who made them. The recorded manifest digest,
  kept off the host, is the origin check; there is no host-held signing key.
