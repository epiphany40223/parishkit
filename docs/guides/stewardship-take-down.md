# Taking down a Stewardship site after its campaign

For the parish's IT person, once a year. A Stewardship site runs one campaign.
Next year's campaign gets a new site, so this year's is taken down.

"Taking down" is three separate things, in this order:

1. **Stop the site** (parts 1 to 4). Nothing is deleted, and the site can be
   started again.
2. **Close its outside access** (part 5): Google, ParishSoft, DNS and so on.
   Some of this can't be undone.
3. **Delete the old data** (part 7), usually about a year later. This can't be
   undone.

Until the site is stopped you need only parts 1 to 4. The rest is for later.

If a step does not go as this page says, stop there and ask for help. A site
that runs a week longer does no harm.

**That the work is finished is no reason to take the site down.** Families ask what
they answered for months, and only the running site can show a Family's whole
answer. The recommendation is to leave it up, with its backups, updates and
monitoring, until setup for next year's campaign begins.

## What is not decided yet

The parish's Administrator (the person in charge of the site, not a server
login) has not decided these yet
([#527](https://github.com/epiphany40223/parishkit/issues/527)). This page
follows the recommendation. Ask before you rely on one.

| Question | Recommended, **not decided** |
| --- | --- |
| How long does the old site stay up? | Until setup for next year's campaign begins, and at least until everything is in ParishSoft and the archive file is saved |
| How long are the old site's data and last backup kept? | Until next year's campaign has finished. Then a person deletes them; the archive file stays |

## Words and values you need

Have the operators' notes at hand. The
[deployment runbook](stewardship-deployment-runbook.md#first-installation) says
what they hold.

- `RUNTIME_ROOT` is the site's data folder: `/opt/parishkit`, unless your notes
  name another.
- `PROJECT` is the site's Compose project name. `sudo docker compose ls --all`
  shows it. A site that the installer made has `parishkit-stewardship`.
- `docker compose ...` is short for
  `sudo docker compose -f RUNTIME_ROOT/config/services/compose.json -p PROJECT`.
  See [Commands and generated paths](stewardship-deployment-runbook.md#commands-and-generated-paths).
- A **set** is one backup: a folder named for its date and time, with three
  files in it.

**Other things may run on the same server.** Look before you start, and write
down what is there: `sudo docker compose ls --all` lists every Compose project,
and `sudo docker ps` every running container. Everything on this page is for
the one project `PROJECT`. **If a second Stewardship site runs on this server,
ask for help before you start:** the two may share timed jobs and files.

Never run any of these, here or later:

- `docker compose ... down -v` (it also removes volumes);
- `docker system prune`, or any other `docker ... prune`;
- `docker stop` or `docker rm` on a list of all containers.

## 1. Check that the site may come down

An Administrator checks these in the Admin portal. The page **Finish the
campaign**, under **Campaign setup**, lists what is left, with links:

- Under **Finish the answers** and **Finish the mail**, no row may say **To
  do**, and somebody must look at each row that says **Look**.
- Under **Keep a copy**, **Final archive file** says **To do** until you
  download the file in part 2.
- **Lists for questions later** always says **Look**. It links the lists to
  download in part 2.
- **Off-site backup** always says **To do** on a site without copies to Google
  Drive. That is all right: part 3 has you copy the last backup by hand. With
  those copies turned on, **To do** means that something is wrong with them.
  Its line says what; put it right before part 3.
- **Next year's starting file** says **To do** until you download it in part 2.
- **Could not check** means that the page couldn't read something just then,
  not that nothing is left. Come back in a few minutes, or open the row's link
  and look there.

All of these must be true too:

- **The campaign has closed.** That happens by itself when its last day ends.
- **The work is finished.** The help topic **After the campaign** gives the
  steps. Nothing waits for review, every accepted change is in ParishSoft, and
  somebody has looked at **Memberships to renew**. Ministry leaders can't sign
  in once the site is down.
- **No email waits.** **Mail queue** shows none waiting or paused. If mail is
  paused, first settle it on **Pause and resume mail**, under **Resolve held
  messages**. On **Sent mail**, look at what **Needs attention** lists.
- **The people who use the site know the day.** Tell Staff, the Ministry
  leaders, and whoever gets a report email. From that day on:
  - nobody can sign in or enter a late answer;
  - report emails stop;
  - pictures, and links to uploaded files, stop working in emails already sent.
- **Whoever updates the site knows the day too,** and starts no update.
- **The Administrator has said yes in writing.**

## 2. Save what only this site has

Do this in the last days, while the site still runs.

### The archive file

This is this year's record for later comparisons, and the one file next year's
site can read.

1. An Administrator opens **Past campaigns** and chooses **Download campaign
   archive**. If the button is grey, the line under it says why.
2. Check the file's name. It must be `stewardship-YEAR.xlsx`. A name that ends
   in `-partial.xlsx` is not the final file.
3. Open the file. On the sheet `metadata`, `is_final` must say `TRUE`. The
   sheet `families` must have a row for each Family that answered. Close the
   file without saving it.
4. Put it in the parish's restricted archive folder. It holds each Family's
   giving and, if the parish asked questions of its own, each Family's answers.
   Anyone who can open the folder can read them, so put it nowhere else.
5. Open it once **from that folder**. Only then is it saved.
6. See that the folder also has the files of the **earlier years** that **Past
   campaigns** lists. Next year's site starts with none of them.

If a late answer or a corrected pledge comes in after this, do all of it again.
After a late answer, the button works again the next day.

Apart from the answers to the parish's own questions, which may hold anything a
Family wrote, the archive holds no names, addresses, comments, census changes or
emails.
Those exist only on this site and in its backups, so the lists below matter too.

### The lists for later questions

In May a Family may ask what it answered. With the site gone, only the lists that
were downloaded can tell. An Administrator downloads them as XLSX. On **Finish the
campaign**, the row **Lists for questions later** links each one; the help topic
**After the campaign**, under **Files for questions later**, says what each holds:

- **Census changes** and **Ministry requests**, each at Stage **Every stage** and
  once more at **History**;
- **Pledges** and **Limitations** at **Every stage**;
- **Additional information** at **History**, with **Include complete Staff workflow
  history** ticked;
- **Answers to your questions**, **Memberships to renew** at **Every status**, and
  **Campaign Family directory** with **Include response columns** ticked, then once
  more with **Response** at **Submitted**, which adds the Families that left.

A review list opens at **To review**, which is empty once the work is done. Its file
would then hold nothing. A list that the campaign doesn't use is greyed out or not
in the menu.

Put the files beside the archive, in the same restricted folder, and open each once
from there. They hold names, addresses, telephone numbers and pledges.

### Next year's wording

1. An Administrator opens **Finish the campaign** and chooses **Download next
   year's starting file**. It holds the pages, texts, emails, pictures, colors
   and campaign settings, and no Family, answer or password.
2. If the row says that a picture or document is missing, upload it again and
   download the file again. Save the ones that didn't fit from **Hosted
   files**, and any file there that no page or email uses.
3. Keep the file with the parish's own papers. The row lists the texts to check
   next year. It can't find everything, so read every text once then.

The new site reads this file when its campaign is created. It then suggests the mail
schedules and report emails from it too.

These are never in the file, so always write them down:

- the parish's name, website, telephone number and online giving link;
- the names and roles on **Users**, and who gets each report email;
- the times when the site refreshes its data from ParishSoft.

Also save the original picture files behind **Campaign images** and **Parish
logos**: the site keeps only smaller copies.

### The notes and the keys

Look at the real things. Don't rely on memory. **Away from the server**, you
must have:

- the site's private backup key, `stewardship-backup.key`, in at least two
  places, with its fingerprint, and its passphrase if it has one;
- a copy of the site's deployment YAML file;
- the deployment ID, `PROJECT`, `RUNTIME_ROOT` and the release's full image
  name, with its `sha256:` part.

No backup can be read without the key, and nobody can make the key again.

## 3. Stop the timed jobs, then take the last backup

Do parts 3 and 4 on one day. A site without its timed backups raises an alert
after 24 hours.

1. **Stop automatic updates.** If the server has the updater, follow step 1 of
   [On a server with the updater](stewardship-deployment-runbook.md#on-a-server-with-the-updater).
   That section also says how to tell. If an update runs, let it end.
2. **Stop the timed backup jobs.** Find their lines:

   ```sh
   sudo grep -rnE 'backup-(worker|uploader)' /etc/cron* /var/spool/cron
   ```

   It shows each line after its file's name and the line's number. Put a `#` at
   the start of each of these lines, and change no other. For a file under
   `/var/spool/cron`, whose name is a user's, use `sudo crontab -u USER -e`. Run
   the command again: every line that it shows must now start with `#`.

   Then stop any other job that copies this site's backups, under another name
   or on another computer. Your notes name it.
3. **Wait for a running job to end.** Both commands must list no container:

   ```sh
   sudo docker ps --filter name=backup-worker
   sudo docker ps --filter label=com.docker.compose.service=backup-uploader
   ```

   Don't stop one that runs. A copy to Google Drive can take hours.
4. **Take the last backup:**

   ```text
   docker compose ... run --rm backup-worker
   ```

   It must print one line with a `manifest_digest`. Keep that line in your
   notes, away from the server.
5. **Copy it off the server.** With copies to Google Drive turned on, run this
   on one line, with the 64 characters of that digest for `DIGEST`:

   ```text
   docker compose ... run --rm backup-uploader upload --config RUNTIME_ROOT/config/services/backup-uploader.yaml --wait-lock 3600 --require-digest DIGEST
   ```

   The line it prints must say `"required_copy": "uploaded"`. Without copies
   to Google Drive, copy the newest folder in `RUNTIME_ROOT/backups` to the
   parish's own storage, away from the server.

### Check the last backup

Do this on the computer that has the private key, never on the server. **Don't
go on to part 4 until all of it is right.**

1. Download the newest set from the Google Drive folder (or the parish's
   storage), not from the server. It must have three files:
   `database.pgdump.sealed`, `files.tar.sealed` and `manifest.json`.
2. Run `sha256sum manifest.json` (on a Mac, `shasum -a 256 manifest.json`). The
   result must be the `manifest_digest` you kept.
3. Open **both** sealed files with the private key. Step 2 of
   [Restore for real](stewardship-backup-runbook.md#restore-for-real) gives the
   `backup-open` command; use the `image` that `manifest.json` names. **Do only
   that part of the step, and don't copy the opened files to the server.** For
   each file, the `plaintext_bytes` and `plaintext_sha256` it prints must be
   those in `manifest.json`, and `recipient_fingerprint` must be your key's.
4. Run the `restore-check` command of the same step, with the same image. It
   must say `"result": "match"`.
5. Check each other copy of the key, as
   [Checking the kept keys](stewardship-backup-runbook.md#checking-the-kept-keys)
   says.
6. Delete the opened files `database.pgdump` and `files.tar`. They hold every
   Family's data and the site's keys, for anybody to read.
7. Write down the date, the set's name, the release's image name, and which
   copies of the key opened it.

This shows that the copy is whole and can be opened. Only a
[restore drill](stewardship-backup-runbook.md#restore-drill) shows that a site
starts from it. Ask whether one was done with this release or a recent one.

If somebody changed something on the site after the backup, take another one,
and check that one.

## 4. Stop the site

1. **Pause the outside monitoring** of the site and of its certificate.
   Otherwise it raises an alarm.
2. **Stop it:**

   ```text
   docker compose ... down
   ```

   This removes the project's containers and networks. The site's data stays in
   `RUNTIME_ROOT`, and the site does not come back after a restart of the
   server. Use `down` exactly as written, never `down -v`.
3. **Check.** `sudo docker compose ls --all` no longer lists `PROJECT`.
   `sudo ls RUNTIME_ROOT` still lists its folders. The sign-in page no longer
   opens. Everything else you wrote down at the start still runs.
4. **Look for networks left over:**

   ```text
   sudo docker network ls --filter label=com.docker.compose.project=PROJECT
   ```

   It should list none. If it lists some, the data is safe, but they can get in
   the way of another site on this server. Remove each one that it lists, by its
   name: `sudo docker network rm NAME`.

5. **Tell the parish office what Families now see.** Whoever chooses a link in an
   old email, or types the site's address, gets the browser's own message that the
   site can't be reached. Pictures in those emails are gone too. Until now they were
   told that the campaign is over. Put a line on the parish's own website, such as
   whom to call with a question about their answers.

**Don't point the old address at another page,** such as the parish's website. The
links in the emails hold each Family's personal key, and the browser would send it
to that page's server. Once next year's site has the address, it refuses an old
link as one that it doesn't know.

While the site is stopped, nobody may run its updater or installer on this
server. The installer can turn automatic updates on again.

**To start it again,** first start the database and Valkey, which `down`
removed too:

```text
docker compose ... up --detach --wait postgres valkey
```

Then follow step 6, "Start and check", of the deployment runbook's
[Upgrade](stewardship-deployment-runbook.md#upgrade): `web` first, then `caddy`,
then the rest. No `caddy` runs yet, so skip the comparison of its Caddyfile.
Then take away each `#` that you put in front of a cron line in part 3, turn the
updater's timer back on if it was on, and resume the monitoring. The site then
goes on where it stopped, report emails included. Never start it once its web
address leads to next year's site.

**If you stop part-way** through parts 3 or 4 and the site is to stay up, do
the same: the cron lines, the timer, the monitoring.

Leave the data where it is. The old site works only in its original folder.

## 5. Close the outside access

Do this once you are sure that the site won't be started again. If it was stopped
early, that is **not before summer**, unless a key was exposed: until then a
stopped site can still be started for a Family's question. **Afterwards a started site can't let anybody sign in or
send email** until it gets new keys.
The last backup can still be opened: that needs only the private backup key and
the release's image.

Remove only what belongs to this Stewardship site. Your notes name each thing.
If the parish's other ParishKit tools use the same one, leave it alone. **If
next year's site is already set up, check each row against its notes too,** and
leave alone what it uses. If you aren't sure which is which, ask first.

| In this order | What to do | Can it be undone? |
| --- | --- | --- |
| Google: domain-wide delegation | In the Workspace Admin console, open **Manage Domain Wide Delegation** and delete the entry with this service account's Unique ID ([setup guide](stewardship-google-setup.md#authorize-domain-wide-delegation)) | Yes, by adding it again |
| Google: service account key | In the Cloud console, open the service account, then **Keys**, and delete its key | **No.** A new key must be made |
| Google: sign-in client | In the Cloud console, open **Google Auth Platform**, then **Clients**, and delete this site's client | For 30 days, in Google's list of deleted clients. Then **no** |
| Google: mail relay | In the Workspace Admin console, remove the Stewardship rule under **SMTP relay service**. Leave other rules, such as the office copier's ([setup guide](stewardship-google-setup.md#turn-on-the-smtp-relay-service)) | Yes, by adding it again |
| ParishSoft API key | If only this site uses it, ask ParishSoft to cancel it. If anything else uses it, keep it | Ask ParishSoft. Next year's site needs a key too |
| Slack, if used | Revoke the bot token of the app made for this site | **No.** A new token must be made |
| DNS | Look at the address in the site's `A` record. If it is the new server's, leave the record alone. If it is still the **old** server's, delete the record. Do this **before** you give up the server or its address: the next owner of that address could otherwise answer under the parish's name | Yes, by adding it again |
| Firewall or router | Close ports 80 and 443 to this server, unless something else on it uses them | Yes |
| Monitoring | Delete the site's checks | Yes |

**The certificate** needs nothing. It is no longer renewed, and it runs out by
itself.

**Leave these in Google:**

- **The Drive folder** with the backups, and the archive folder.
- **The sending mailbox.** If the backup folder is in that user's own My Drive,
  deleting the user can delete the backups. Its **Sent** folder may also hold
  copies of the emails to Families. Ask the Administrator how long to keep
  them.
- **Comprehensive mail storage.** It is a setting for the whole parish, not for
  this site.
- **The domain's TXT record** for Search Console, and the Cloud project. Next
  year's site can use both.

Last, delete leftover copies of Google's key files on your own computers.

Google's own pages, read on December 24, 2026:
[delegation](https://knowledge.workspace.google.com/admin/apps/control-api-access-with-domain-wide-delegation),
[keys](https://docs.cloud.google.com/iam/docs/keys-create-delete),
[sign-in clients](https://support.google.com/cloud/answer/15549257).

## 6. What to keep, and for how long

| What | How long |
| --- | --- |
| The archive file of every year | Always. Each new site needs them for its comparisons |
| The last backup set, in Google Drive or the parish's storage | Until next year's campaign has finished (**not decided**) |
| The private backup key, all its copies and its passphrase | As long as any set made with it |
| The deployment YAML, the deployment ID, and the other notes | As long as the backup: a restore needs them |
| The old data on the server | Until next year's campaign has finished (**not decided**) |
| The starting file and the saved wording, with the names from **Users** | Until next year's site has it |
| The [lists for later questions](#the-lists-for-later-questions) | Ask the Administrator |
| Personal data elsewhere: reports that people downloaded or got by email, the sending mailbox's **Sent** mail, and the mailbox that got the Testing emails | Ask the Administrator |

Nothing deletes these by itself. Once the site is stopped, the copies in
Google Drive stay until a person deletes them, and next year's site never
touches them. Put a date in the parish's calendar.

If a rented server is too expensive to keep that long, ask the Administrator.
Without it, the checked backup is the only way back.

## 7. Delete the old data, last of all

**Nothing here can be undone.** Do it only when all of these are true:

- next year's campaign has finished;
- the archive file opens from the parish's archive folder, and next year's site
  has imported it (its **Past campaigns** page lists the year);
- the Administrator has said yes in writing, for each row of the table.

| Delete | What is gone for good |
| --- | --- |
| The old data on the server | Every answer, decision, email record, uploaded file and log of the old site, its own keys, and the backups on the server |
| The old site's backup folder in Google Drive | Every off-site copy of all that |
| All copies of the private backup key, **last** | The way to open any set that was forgotten somewhere |

### The old data on the server

First run `hostname` and `sudo docker compose ls --all`, and be sure of three
things:

- You are on the **old** server.
- **Next year's site doesn't run on it.** If it does, stop and ask for help:
  some of the files below may be its own.
- **The old site is stopped:** the list doesn't show `PROJECT`. If it does,
  somebody started the site again. Stop, and ask for help: it may hold something
  that was never saved.

**If the server ran nothing but this site,** delete the whole server at the
hosting company, with its disks, snapshots and backup images. You need no
command on it. If it is the parish's own machine, erase its disks before
anybody else uses it.

**If anything else runs on the server,** delete only this site's own things:

1. List the site's folder: `sudo ls -A RUNTIME_ROOT`. A Stewardship site has
   `backups`, `cache`, `config`, `credentials`, `logs`, `reports` and `run`,
   and files whose names start with `.stewardship-`. After a restore it can
   also have folders with `.pre-restore-` in their names.
   **If you see anything else, stop and ask for help.**
2. Look for ParishKit's command-line tools. They use folders with the same names
   in `/opt/parishkit`, and their settings and keys would go too:

   ```text
   sudo find RUNTIME_ROOT/config RUNTIME_ROOT/credentials -maxdepth 1 -type f
   sudo grep -rn 'pk-' /etc/cron* /var/spool/cron
   ```

   **If either shows anything, or an error, or if you know that the tools are
   used here, stop and ask for help.**
3. Look in the deployment YAML, under `paths`, `secrets`, `postgres` and
   `valkey`. **If a path there doesn't start with `RUNTIME_ROOT`, stop and ask
   for help:** the site keeps data or keys elsewhere too, perhaps in a folder
   that it shares.
4. Delete the site's folder. For `RUNTIME_ROOT`, type the same path that you
   listed in step 1, and read the line again before you press Enter:

   ```text
   sudo rm -rf RUNTIME_ROOT
   ```

   This deletes the database, the uploaded files, the site's settings and keys,
   its logs, and all its backups on this server. Then `sudo ls -A RUNTIME_ROOT`
   must say that there is no such folder. If `rm` said that the folder is busy,
   it is where a disk is attached: `ls` must then show nothing.
5. Turn off and delete what the site left elsewhere. Some of these may not be
   there:
   - this site's lines in the crontabs, which the command in part 3 finds, or
     the file `/etc/cron.d/parishkit-stewardship`;
   - the updater's timer, already off since part 3, and its files:
     `/etc/systemd/system/parishkit-stewardship-update.timer` and
     `parishkit-stewardship-update.service` beside it,
     `/usr/local/sbin/parishkit-stewardship-update`, and the folders
     `/var/lib/parishkit-stewardship`, `/etc/parishkit-stewardship` and
     `/usr/local/lib/parishkit-stewardship`;
   - the firewall rule's unit: first
     `sudo systemctl disable --now stewardship-offline-input-drop.service`,
     then its file in `/etc/systemd/system`. The rule itself goes at the
     server's next restart;
   - the file `/etc/parishkit/stewardship-deployment.yaml`, if you have your
     copy. Leave the rest of `/etc/parishkit`;
   - the logs `/var/log/stewardship-*.log` and
     `/var/log/parishkit/stewardship-*.log`.

   Then run `sudo systemctl daemon-reload`.
6. Free the disk space of the site's program images. Look for them with
   `sudo docker image ls --all --digests`. For each one from
   `ghcr.io/epiphany40223/parishkit/stewardship`, run
   `sudo docker image rm IMAGE_ID`, without `-f`: Docker then refuses one that
   a container still uses. Leave the other images and Docker itself. If you find
   none, go on: an image holds no parish data.
7. If the hosting company keeps snapshots or backup images of this server, they
   hold the old data too. Look at what else they serve, and ask the
   Administrator whether to delete them or let them run out.
8. Check that everything else you wrote down still runs.

### The backups and the key

1. In Google Drive, open the **old** site's backup folder. Compare its link
   with your notes: next year's site has a folder of its own. Move the old
   folder to the trash. Google deletes it for good after 30 days, so until then
   you can still take it back.
2. Delete copies of the sets anywhere else, such as in the parish's storage or
   on the computer where you checked them.
3. Compare the old key's fingerprint with the one that next year's site uses
   (**Integrations**, then **Backup encryption key**). **If they are the same,
   keep the key.** If not, delete every copy of `stewardship-backup.key`, once
   the 30 days are over. Ask each person who holds one.

### Personal data elsewhere

Do what the Administrator decided for the last row of
[part 6](#6-what-to-keep-and-for-how-long). If the reports go, ask Staff and the
Ministry leaders to delete the ones they downloaded or got by email. The archive
files stay.

## 8. Next year's new site

Follow [Installing Stewardship with the installer](stewardship-install.md) and
the [Google setup guide](stewardship-google-setup.md). Start weeks ahead: the
installer is new, and Google can take a day to apply a change. These things
trip people up:

- **Use a new server.** The installer refuses a server that still has the old
  site's data, settings or timed jobs, and one where ParishKit's command-line
  tools use `/opt/parishkit`. Don't delete or move the old data to get past
  that. Ask for help.
- **Don't restore the old backup on it.** That brings back the old site with
  its old campaign, not a new one.
- **The same web address is fine,** once the old site is stopped. Point the
  `A` record to the new server before you install. Don't install again and
  again on one day: only a few certificates a week are given out for one name.
- **Google needs new entries:** a sign-in client, a service account key, the
  delegation, and a relay rule with the **new** server's address.
- **Give the new site its own backup folder** in Google Drive, never the old
  site's. Make a new backup key pair, and keep the old key beside the old
  backup.
- **Nothing is carried over by itself.** After setup, open **Create the campaign**,
  choose **Start from last year's file** and give it the starting file. The wording,
  pictures and settings then come along. Check the dates, funds and Ministries in the
  form. **Dates and mail schedules** then suggests last year's schedules and report
  emails: look at them and add them. Enter the users from what you saved, and add the
  people who get a report email.
- **A large starting file needs a fast connection.** The largest, 28 MB, needs an upload
  speed of about 1.6 Mbit/s and then takes three minutes.
- **Import the archive files** on **Past campaigns** once the campaign has been
  created: last year's, and every earlier year's, one at a time.
- **Old codes and links don't work on the new site.** Families get new ones.
- **It starts in Testing.** No Family gets an email before the site goes live.

When the new site works, go back to [part 6](#6-what-to-keep-and-for-how-long)
and put the date for part 7 in the calendar.
