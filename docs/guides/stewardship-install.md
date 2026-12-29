# Installing Stewardship with the installer

For a volunteer who sets up one new Stewardship site. The installer is new: if a
step is not as this page says, stop and [ask for help](#if-it-stops).

In every command, put your own values for `stewardship.example.org` (the site's
name), `USER` (`root`, or the login name from the hosting company), `X.Y.Z` and
`YYYY-MM-DD`.

## What you need

- A new server with Ubuntu 24.04 and nothing else on it: an Intel or AMD
  processor (not ARM), 4 GB of memory (8 GB is better), a 40 GB disk, and a
  public IPv4 address that does not change.
- Whoever manages the parish's domain name, for steps 1 and 3.
- A Google Workspace administrator, for steps 3 and 9.
- The Google account address of the site's first Administrator.
- The parish's ParishSoft API key, for the site's setup wizard.
- A second trusted person, who keeps a copy of the backup key.

Steps 1 to 4 can take some days, waiting for people and for Google. Step 8 takes
10 to 30 minutes, or longer on a small server.

## Steps

1. **Name the site.** Have a DNS `A` record made for the site's name, with the
   server's public address, and no `AAAA` record (at Cloudflare, "DNS only"). On
   your own computer, run `nslookup stewardship.example.org`. When the record
   works, perhaps after some hours, the **last** address shown is the server's;
   the first is your own network's.

2. **Open the firewall.** On your hosting company's website, let everyone reach
   TCP ports 80 and 443 of the server. If you can limit port 22 to your own
   address, do so. If that address changes, change it there before you log in.

3. **Set up Google.** With the Google Workspace administrator, follow steps 1 to
   4 of the [Google setup guide](stewardship-google-setup.md). Download the
   client's JSON file as soon as it is made. Skip "The file the host needs".

   On the same day do [step 5](stewardship-google-setup.md#5-the-mail-service-account),
   since Google can take a day to apply it. Include its parts about Google Drive,
   and make the folder as step 3 of
   [Off-site copies to Google Drive](stewardship-backup-runbook.md#off-site-copies-to-google-drive)
   says. Keep step 5's key file on your own computer, for the setup wizard.

4. **Make the backup key** on your own computer, never on the server. Follow
   [The key computer's openssl](stewardship-backup-runbook.md#the-key-computers-openssl)
   and then [Making the pair](stewardship-backup-runbook.md#making-the-pair). Stop
   before "Installing the public key": the installer does that.

5. **Copy two files to the server.** In a terminal on your own computer (on
   Windows, Git Bash), first run `ssh USER@stewardship.example.org`. If it asks
   whether to continue connecting, type `yes`. If it asks for a new password, set
   one. Then type `exit`. If the company gave you a key file, write `-i` and that
   file's full path after `ssh` and `scp` in every command here.

   Then go to the key's folder (with `-2` if you added that) and move Google's
   file there:

   ```sh
   cd ~/stewardship-backup-key-YYYY-MM-DD
   mv ~/Downloads/client_secret_*.json google-client.json
   ```

   If `mv` gives an error, Downloads has no such file or several: leave only the
   newest there, and run it again. Then copy:

   ```sh
   scp google-client.json stewardship-backup.pub USER@stewardship.example.org:
   ```

6. **Log in to the server,** then show where the two files are:

   ```sh
   ssh -o ServerAliveInterval=60 USER@stewardship.example.org
   ```

   ```sh
   realpath -e google-client.json stewardship-backup.pub
   ```

   Keep the two lines that it prints for step 8.

7. **Copy the line that installs.** On the
   [releases page](https://github.com/epiphany40223/parishkit/releases), find the
   newest release whose tag starts with `stewardship-v`. In its notes, under
   **Install on a new server**, is one long line that starts with `curl` and ends
   with `sudo bash`. Copy the whole line, and keep it: you need the same one if
   you run it again. If the notes have no such line,
   [fetch the installer yourself](#fetching-the-installer-yourself) instead.

8. **Install.** Paste the line on the server, and press Enter.

   It checks the server, fetches the installer, checks that the project's own
   release process made it, and starts it. To see only whether the server can be
   used, end the line with `sudo bash -s -- --check-host`: that changes nothing.

   When it asks for the two files, give the lines from step 6. In its summary,
   compare the server's address and the key's fingerprint with your own, and read
   every warning. Nothing is changed until you type `y`.

   Keep the window open and your computer awake; it can be silent for many
   minutes.

9. **Do what its closing list says,** in that order.

10. **Delete the two copied files from the server,** once Stewardship is
    installed and not before. In a new terminal window on your own computer:

    ```sh
    ssh USER@stewardship.example.org rm google-client.json stewardship-backup.pub
    ```

    Delete `google-client.json` on your own computer too, but keep the rest of
    the key's folder.

## If it stops

- Do what the last lines say, then run the same line again, not a newer
  release's. If the connection broke, first log in again.
- If it says only `curl:` and an error, or `syntax error`, nothing was run. Copy
  the whole line from the release's notes again.
- Delete nothing on the server unless the installer tells you to.
- For help, ask the person who looks after ParishKit for the parish. Send them
  privately the last lines on the screen and what this prints:
  `sudo tail -n 50 /var/log/parishkit/stewardship-install.log`.
- If there is no such person, open an
  [issue](https://github.com/epiphany40223/parishkit/issues). Issues are public:
  leave out the site's name, people's names, logs and files.
- **Never send anybody** a `.json` file from Google, `stewardship-backup.key`, a
  password, or a file from `/opt/parishkit`.

## Installing step by step

Step 8's line trusts GitHub's website for the short script that it runs. Two
slower ways check more before anything runs as `root`. In both, `X.Y.Z` is the
number in the release's tag, after `stewardship-v`.

**Check the script first.** On a computer with a current, logged-in
[GitHub CLI](https://cli.github.com/), download
`parishkit-stewardship-install-X.Y.Z.sh` from the release's Assets, and run there:

```sh
gh attestation verify parishkit-stewardship-install-X.Y.Z.sh --repo epiphany40223/parishkit --signer-workflow epiphany40223/parishkit/.github/workflows/release.yml --source-ref refs/tags/stewardship-vX.Y.Z
```

It must succeed. Copy the file to the server as in step 5, and run it there in
place of step 8's line:

```sh
sudo bash ./parishkit-stewardship-install-X.Y.Z.sh
```

### Fetching the installer yourself

This is the other way, without the script. On the server, run the first line
alone, then the others:

```sh
sudo -i
```

```sh
V=X.Y.Z
U=https://github.com/epiphany40223/parishkit/releases/download/stewardship-v$V
curl -fsSL --proto-redir =https --remote-name-all $U/parishkit-stewardship-install-$V.pyz $U/SHA256SUMS
sha256sum --check --ignore-missing SHA256SUMS
```

It must print the installer's name and `OK`. If not, do not go on: check the
number and run these four lines again. You can also check
[who made the file](#checking-who-made-the-installer). Then, in place of step 8's
line:

```sh
python3 -IS parishkit-stewardship-install-X.Y.Z.pyz
```

If it stops and you run it again, use the same file. If the connection broke, run
`sudo -i` first.

The installer keeps its own log, `/var/log/parishkit/stewardship-install.log`. To
keep what it shows as well, add `| tee install.log` to the end of the line; its
questions and your answers are not in that file. If you use `sudo` in that line
in place of `sudo -i`, put it directly before `python3`. Do not end the line with `&`: the
installer would stop at its first question until you type `fg`.

## Checking who made the installer

Step 8's line does this by itself. For an installer that you fetched yourself,
this check proves that the project's own release process made the file.
Download it on a computer with a current, logged-in
[GitHub CLI](https://cli.github.com/), and run there:

```sh
gh attestation verify parishkit-stewardship-install-X.Y.Z.pyz --repo epiphany40223/parishkit --signer-workflow epiphany40223/parishkit/.github/workflows/release.yml --source-ref refs/tags/stewardship-vX.Y.Z
```

It must succeed. Then run `sha256sum` (on a Mac, `shasum -a 256`) on this file and
on the server's: the numbers must be the same.
