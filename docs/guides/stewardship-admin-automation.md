# Stewardship Admin automation: operator guide

The Admin automation command line lets an operator, a script or an AI
assistant on the deployment host run Admin commands as a named
Administrator, without clicking through pages. The
[Admin automation specification](../specs/stewardship/admin-automation/spec.md)
defines it; this guide says how to use it
([ADM-11](../tasks/stewardship/admin-portal.md#adm-11-admin-automation-interface)).
It has the session commands (`login start`, `login wait`, `logout` and
`whoami`) and the generic interface,
[`pages`, `get`, `post` and `help`](#pages-and-forms-pages-get-post-and-help),
which reads every Admin page automation does not exclude and submits any
form a page offers, review dialogs' Apply included.
[#2780](https://github.com/epiphany40223/parishkit/issues/2780) removed
every per-page command, the deprecated `sessions` and the `commands`
catalog; `pk-admin pages --search WORD` finds the page that replaces one.
What a retired command offered that no page does went with it, by the
Administrator's decision, without a replacement.

Anyone who can run Docker on the host already controls the deployment; the
command line adds no limits on top of that, only notices and audit (see the
specification's [threat model](../specs/stewardship/admin-automation/spec.md#threat-model)).
Treat a full-scope session file like the Administrator's own signed-in
browser.

## Before the first session

The host wrapper is
[`tools/stewardship-ops/pk-admin`](../../tools/stewardship-ops/pk-admin), a
POSIX shell script; copy it to the host (it needs `docker`, `openssl` and
standard tools such as `stat`, `base64`, `head`, `mktemp`, `tee`, `wc`,
`ln` and `pgrep`, and no Python; without `pgrep`, from the `procps`
package, it refuses every command but `exports clean`, since it stops what
it starts by walking the process tree;
[how to get it without a checkout](stewardship-operator-scripts.md#settings-and-safety)).
Run it in a root shell (`sudo -i`), never as the application user (10001).
Run it in the foreground of a shell, or from a service or a cron job, never
under `nohup` or as a background job (`&`) of a non-interactive script: started
with HUP, INT, QUIT, TERM or CHLD ignored it could not stop what it starts,
so it refuses with exit 2 and names the signal (only `exports clean` runs
anyway).

Session files live in `ROOT/run/admin-automation`, where `ROOT` is
`PARISHKIT_ROOT` or `/opt/parishkit`. `ROOT` belongs to the application user
with mode `0700`, so no login but root reaches that directory, or the Compose
file. Create the directory once, as root:

```sh
install -d -o root -g root -m 0700 ROOT/run/admin-automation
```

**Never change the owner, mode or access list (`setfacl`) of `ROOT`,** to let
another login in: the next update would stop with the site down. If somebody
did, or followed an older version of this guide, undo it:

```sh
setfacl -b ROOT ROOT/run
chown 10001:10001 ROOT ROOT/run
chmod 0700 ROOT ROOT/run
chown -R root:root ROOT/run/admin-automation
```

The last one keeps the sessions made under another login: `pk-admin` refuses a
file that is not its own login's.

The directory is in no backup and mounted into no container, so a session
is never restored from a backup and the web process never sees a session
file. Nothing cleans `ROOT/run` today; any future cleanup of it must skip
this directory. A host rebuild that changes `/etc/machine-id` ends every
session; pair again.

On a site that the installer made, first run this in every new root shell:

```sh
export PK_ADMIN_PROJECT=parishkit-stewardship
```

The wrapper reads these settings, all optional elsewhere:

| Variable | Default | Meaning |
| --- | --- | --- |
| `PARISHKIT_ROOT` | `/opt/parishkit` | The deployment root |
| `PK_ADMIN_COMPOSE_FILE` | `ROOT/config/services/compose.json` | The rendered Compose file the deployment runs |
| `PK_ADMIN_PROJECT` | `stewardship` | The Compose project name; a site that the installer made needs [another](stewardship-deployment-runbook.md#commands-and-generated-paths) |
| `PK_ADMIN_WEB_CONFIG` | `ROOT/config/services/web.yaml` | The web configuration, as the web container sees it |
| `PK_ADMIN_SESSION` | none | The session to use when `--session` is not given |
| `PK_ADMIN_EXPORT_DIR` | `SESSION_DIR/exports` | Where a plain `--out` name is saved (see [saving an export's file](#saving-an-exports-file)) |
| `PK_ADMIN_MACHINE_ID` | `/etc/machine-id` | The machine identity file the host digest is computed from |
| `PK_ADMIN_LOG_FILE` | `SESSION_DIR/pk-admin.log` | The wrapper's own log (`--log-file FILE` overrides it) |

The wrapper's own log keeps what an interrupted run gave up on: a stop of a
watch that did not finish within 10 seconds, a watch's last document that
did not arrive within 5 seconds, and any process number it refused to
signal. Each line has the time and the wrapper's process ID, and also
appears on standard error. The file is created owner-only on first use and
only appended to; a run that ends by itself writes nothing. If it cannot be
written, the run is otherwise unchanged.

## Pairing a session

1. Choose a short session name (1 to 32 of `a-z`, `0-9` and `-`) and a
   label that says what the session is for, with no personal data (every
   Administrator sees it). Ask the Administrator which address they sign in
   with.

   ```sh
   pk-admin login start --name ops --label "send monitoring" \
     --expect-email ADMIN_ADDRESS --scope read-only --days 7
   ```

   It creates `ROOT/run/admin-automation/ops.session` with a fresh secret
   and prints, at once, a document with `user_code`, `approve_url` and
   `expires_at` (ten minutes from now).
2. The Administrator opens the link
   (`/admin/users/automation/approval/`) in a browser signed in to the
   portal, and enters the user code. A sign-in of any age will do.
   The page shows the label, the address and the requested scope and
   lifetime, which they may lower but not raise, and **Approve**. A code
   meant for another address gets the same reply as a wrong code.
3. Collect the session:

   ```sh
   pk-admin login wait --name ops
   ```

   It waits up to ten minutes. `pairing_pending` (exit 5) means it is not
   approved yet: run it again. `pairing_expired` (exit 5) means the code ran
   out first; the wrapper deletes the file, so start again.

Choose `read-only` for an assistant that only watches, and the shortest
lifetime that fits the task (at most 30 days). A full-scope session can run
every Admin action the Administrator can, including the irreversible ones,
without asking again.

## Running commands

```sh
pk-admin whoami
pk-admin --session ops whoami
pk-admin pages
pk-admin get index
```

#2780 removed `pk-admin sessions` and `pk-admin commands`: Automation
access (`pk-admin get automation_access`) and `pk-admin pages` replace
them. The documents and fields described next are the session commands'
(`pk-admin/1`); the generic verbs' documents are in [Pages and
forms](#pages-and-forms-pages-get-post-and-help). Choosing the session,
forwarding standard input, deleting session files and exit 127 apply to
every command.

The session is `--session NAME`, else `PK_ADMIN_SESSION`, else the only file
in the directory; with several files and no choice the wrapper lists them
and exits 2. Each command prints exactly one JSON document (schema
`pk-admin/1`) on standard output; warnings, such as a session with less than
72 hours left, and structured logs go to standard error. The document's
fields, the exit codes and the error codes are in the specification's
[running a command](../specs/stewardship/admin-automation/spec.md#running-a-command).
Exit 3 means that nothing changed, so run it again; after exit 6 a change
may have been made, so read the page before you send anything again.
On exit 3 or 6, keep the `startup_rejected` or
`task_failed` line from standard error and its `correlation_id` when you
report the failure (see
[correlation and logging](../specs/stewardship/admin-automation/spec.md#correlation-and-logging)).

The wrapper sends the session secret on standard input, never as an
argument, and forwards your own standard input only when the command line
has a `-` input (no command prompts), so an interactive run never waits
for input. It deletes the
session file only when a command exits 5 reporting `session_ended`, after a
successful `logout`, when `login wait` reports `pairing_expired`, and when a
`login start` fails or is interrupted. `session_missing` keeps the file: the
name may be wrong, or a database restore may be under way. Exit 127 means
`docker`, or `pk-stewardship` in the web container, was not found.

## Pages and forms: `pages`, `get`, `post` and `help`

The generic interface reaches every Admin page the way a person does, with
no command per page; the per-page commands it replaced are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). The rules
are the [admin automation specification](../specs/automation/spec.md)'s;
Stewardship's choices are in
[its specification](../specs/stewardship/admin-automation/spec.md#generic-interface).

```sh
pk-admin pages --search pause
pk-admin help
pk-admin help pause-and-resume-mail
pk-admin get delivery_control > controls.json
pk-admin post --from controls.json --form preview_pause reason=- \
    < reason.txt > preview.json
pk-admin post --from preview.json --form confirm --yes
pk-admin get configuration_request request_id=ID --watch 5
pk-admin get mail_queue --out queue.json
pk-admin get report_export_download request_id=ID --out export.xlsx
pk-admin post logs --form table-export --submit format=csv --out logs.csv
pk-admin post parish_settings --form settings-form \
    website=https://parish.example.org > review.json
pk-admin post --from review.json --form parish-review-apply
pk-admin post integration_settings --arg target=slack --form integration-form \
    --secret candidate=slack.key --yes
```

- **Help.** `help` prints the verbs' usage and the name and title of each
  topic of the help centre; `help TOPIC` prints that topic as plain text.
- **Reading.** `get PAGE` prints the page as one JSON document (schema
  `pk-page/1`): its notices, tables, links and forms, each form with
  everything needed to submit it. `--html` or `--text` prints the rendered
  page instead, for debugging, with every token and secret masked. A
  mistyped `NAME=VALUE` is refused: by the page itself (exit 1,
  `invalid`), or by the command when the page never looks at that name
  (exit 2, `usage`, with the names it looked for in the error's
  `detail`). A few retired names that pages still accept from old links
  are ignored instead: `start`, `end` and `zone` on `information_queue`
  and `census_changes`, which have no date filter, and `inactive` and
  `grain` on the Response dashboard.
- **Submitting.** `post` submits a form exactly as the page offers it:
  `--from FILE` takes it from a saved document, `FIELD=VALUE` gives what a
  person would type or choose, and `FIELD=-` reads one value from standard
  input. A form that asks for confirmation needs `--yes` (exit 4 without
  it); the response is the page the form lands on, with its outcome.
- **Review dialogs.** Where the page reviews a change in a dialog before
  Apply, `post` of the page's form (Save, Review, Start go-live) prints the
  review: its text and its Apply form, named after the dialog (such as
  `parish-review-apply`), with the signed review among its hidden fields.
  `post --from` that document's Apply form applies the change, with `--yes`
  where its `confirm` says so. A review expires as on the page (15 or 5
  minutes); review again after that. Saving an integration with a new key
  (`--secret candidate`) needs no review: the page's key confirmation is
  the browser's own, and the key goes with the save, which needs `--yes`.
- **Steps across commands.** What a page remembers between steps for a
  person in a browser (Go live's passed Check, for example) carries from one
  command of a session to the next, for twelve hours after the last
  `get` or `post`; `logout` forgets it.
- **Values to copy.** A value the page shows for you to copy (the Backup
  encryption key change's challenge) is in the document's `outputs`, by
  name.
- **Files.** The wrapper reads every file you name and sends it to the
  command, which never sees the path: `--from FILE`, `FIELD=@PATH` (an
  upload: a regular file of at most 32 MiB) and `--secret FIELD=PATH|-`.
- **Secrets.** The integration key (`candidate`) and the Backup encryption
  key change's public key (`public_key`) and proof code (`code`) are given
  only with `--secret`, read as the key options are: a private file of
  yours (mode 0600 or stricter), or standard input with echo off at a
  terminal. The public key is read from its file only, and a file that
  holds a `PRIVATE KEY` is refused before anything is sent.
- **`--out FILE`.** Writes the document, the rendered page or a download (a
  page whose `kind` is `file` in `pages`: read with `get`, or, for an
  export its page's form posts, such as System logs' Export, with that
  form's `post`) to a new owner-only file, never
  overwriting one; a plain name goes in the export directory, while
  `--from FILE` and other tools read a plain name from the current
  directory, so the examples below run from the export directory
  (`cd "$PK_ADMIN_EXPORT_DIR"` first) or use the path the command prints.
  The file is
  checked against the size and SHA-256 the command reports, and only its
  path, size and `sha256` are printed. A page that shows Family-level
  personal data is read only this way, and only from a full-scope session;
  delete the file once used.
- **`--watch SECONDS`.** Re-reads a page while work it follows is
  running on the server (2 to 300 seconds apart) and prints one document
  per read until that work finishes or hands back to you (exit 0),
  `--timeout` passes (default and most, three hours; exit 7) or you press
  Ctrl-C (exit 7 inside the container, 130 from the wrapper). The
  document's `live` says whether anything runs: a task, export,
  configuration change, key change, send, load or go-live step on its
  way, or System health's backup request or full refresh. A page that
  waits for you (a go-live step that failed or is ready to confirm) or
  only re-reads itself (a settings page, a list, System health with
  nothing running) is not live, so its watch ends after one read
  (#2830). Its later reads are passive, as the page's own are.
- **Filters.** A filter form's (`table-filters`) Apply filters is its
  default, so `get --from FILE --form table-filters NAME=VALUE ...` needs
  no `--submit`; `--submit filters=clear` is Clear filters, which sends
  only what the page keeps (its sort, size, time zone and view) and takes
  no `NAME=VALUE`, as on the page. The filters are also the page's query:
  `get PAGE NAME=VALUE ...`.
- **Confirmations.** A form marked `confirm` needs `--yes` and is
  refused without it (exit 4) before anything is sent: a privileged,
  irreversible or acknowledged Apply, a form with an acknowledgement to
  tick (`--yes` does not tick it: give its field too), and every form a
  page asks about in its confirmation dialog first (deleting or removing
  something, revoking a session), the Apply of a review that deletes or
  removes something, as well as Email Ministry leaders' Apply, Sent mail's
  bulk Send again, Report emails' Send now and the Apply of a schedule's, an
  email text's, a report email's or a date change's review that says an email
  goes out at once, which send email that cannot be recalled.

## Ending sessions

- `pk-admin logout` ends the session and deletes its file. If another
  ending (a revocation, for example) got there first, it reports
  `"ended": false` with `"reason": "already_ended"` and that ending's
  `end_reason`, exits 0 and still deletes the file.
- **Automation access** (`/admin/users/automation/`, in the Users and
  access group) opens on every live session of any Administrator; any of
  them can be revoked there. Tick **Include ended sessions** to also see
  your own sessions that ended in the last 30 days, and choose a column
  heading to sort a table. Revocation takes effect at the next command.
- `pk-admin get automation_access` reads the same page; add `ended=yes`
  for your own ended sessions, and `live_sort` or `ended_sort` to order a
  table as the page does.
- A session ends by itself at its deadline, when its Administrator loses the
  Administrator role or is disabled or removed, and after an offline
  Admin-access recovery.
- Using a session file from another host ends it (`host_mismatch`).

## Notices and alerts

Automation access lists **Automation notices**, one for each approval,
refused use, ending and privileged action, until each Administrator
acknowledges it, and Home shows each Administrator how many are waiting.
Approvals and refused uses also go out by email and, when
configured, Slack, as the fixed-text alerts `automation_approved` and
`automation_refused` (see the
[operational alerts guide](stewardship-operational-alerts.md#automation-incident-kinds)).
Revoke at once any session nobody recognizes, on Automation access.

## Restore and ending every session

A restored database holds the restored sessions' digests while the session
files survive on the host, so every restore ends them all before `web`
starts. With every online service stopped:

```sh
docker compose ... run --rm admin-recovery revoke-automation-sessions \
  --config RECOVERY_CONFIG --reason restore
```

It prints only a count. Run it with `--reason revoked_by_operator` to end
every session at once for any other reason; it is offline in either
case, so stop every online service first, and every session, including
ones still in use, must then be paired again. It is part of the
[real restore](stewardship-backup-runbook.md#restore-for-real) and the
v1 [manual restore](../plans/stewardship/v1-launch.md#manual-restore-for-v1-replaces-item-2).

While the Restore review is open `pk-admin` cannot be used: every session
has ended and the approval page is closed. Review and release the site in a
browser, then pair again. Held emails that nobody decided can then be
decided with `pk-admin`.

## Status commands

The status commands, `schedule show` the last, are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)): their
pages are read with `get`
([pages and forms](#pages-and-forms-pages-get-post-and-help)). Dates and
mail schedules is `pk-admin get schedule_settings`; a read-only session
reads it, and it records no view event, like the page.
[Background work and the mail queue](#background-work-and-the-mail-queue)
and [Going live](#going-live) run their pages through `get` and `post`,
and some of those pages show personal data.

Home and System health are read as pages
([pages and forms](#pages-and-forms-pages-get-post-and-help)):
`pk-admin get index`, and `pk-admin get system_health --out FILE` (it shows
personal data, so only to a file and from a full-scope session; add
`--watch 60` to follow it while a Take a backup now request or a full
ParishSoft refresh runs; with neither running, the watch ends after one
read, though the page keeps checking itself: it is for following work,
not for waiting until the system is healthy). System health's actions (Take a backup now,
Accept this change once, Turn off debug logging and Allow debug logging
again) are its forms, posted with `pk-admin post system_health`; each
confirmation is privileged, so it needs `--yes`. The `status` and
`system health` commands and those actions' commands are retired (#2780).

### Background work and the mail queue

Background work, a task's page, the Mail queue and the Family email sends
are read with `get`; `task list`, `task show`, `mail queue` and `send
history` are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)).

```sh
pk-admin get background state=failed size=20
pk-admin get background_task_page task_id=TASK_ID
pk-admin get mail_queue --out queue.json
pk-admin get mail_queue_status
pk-admin get family_email_sends --out sends.json
```

Background work's filters, sorting and paging are its page's query
(`state`, `task_type`, `page`, `size`, `sort`); a value the page refuses is
exit 1 (`invalid`, as for any value a page refuses in a `get`). Neither
Background work page shows personal data, so a read-only session reads
them. The Mail queue and the Family email sends show Family data, so they
are read with `--out`, from a full-scope session; the queue's polled status
region, `mail_queue_status`, holds its counts and the Family send's progress
without them, and any session reads it.

A task's page shows its task running while it is queued, running or
waiting to retry, and the Mail queue while email is queued, sending or
waiting to retry, or a send runs or is about to start, so `get --watch`
follows them and ends once the task has finished or nothing is left to
send, as `task show --watch` and `mail queue --watch` did
([#2830](https://github.com/epiphany40223/parishkit/issues/2830)). The watch
also ends when preparing go-live's mail has failed and no other email waits,
since nothing more happens until somebody chooses Retry on Production
activation.

### Going live

The [Go live page's](../specs/stewardship/admin-portal/spec.md#go-live-page)
steps and Production activation run through `get` and `post`, as the
pages run them; the `go-live` commands are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). In the
order of the
[launch runbook's Production activation](stewardship-launch-runbooks.md#production-activation):

```sh
pk-admin get go_live                               # Check
pk-admin post go_live --form verify > checked.json # readiness and public web address
pk-admin get go_live_families --out testing.json   # Testing responses
pk-admin post --from checked.json --form review > start.json
pk-admin post --from start.json --form go-live-start-review-apply --yes
pk-admin get go_live_prepare                       # Prepare
pk-admin post go_live_prepare --form retry         # a failed box's Retry
pk-admin post go_live_prepare --form again         # Refresh and check again
pk-admin post go_live_prepare --form review_stop > stop.json
pk-admin post --from stop.json --form go-live-stop-review-apply --yes
pk-admin post go_live --form retry_stop            # Retry stopping go-live
pk-admin post go_live_confirm --form review > confirm.json
pk-admin post --from confirm.json --form go-live-confirm-review-apply \
    typed=Production --yes
pk-admin get production_progress                   # Production activation
pk-admin post production_progress --form retry     # mail preparation's Retry
pk-admin post production_progress --form review_cancel > cancel.json
pk-admin post --from cancel.json --form production-cancel-review-apply \
    reason=- --yes < reason.txt
```

Each post runs the page's own code, so the page's rules and server checks
apply unchanged, and a page offers a form only when the step allows it.
Start go-live, Confirm Production and Cancel go-live are irreversible:
their Apply forms need `--yes`, and the Administrators are notified that
an automation session took an irreversible action. Stop go-live's Apply
needs `--yes` too, as the page asks about it first. Testing responses shows
Family names, so it is read with `--out`, from a full-scope session, and
its file kept private; it holds one page of the list (50 Families by
default), so follow its pager with `get --from testing.json --form ID`.
Prepare, Production activation and Check mark themselves as running
while their work runs (Prepare's boxes, mail preparation, a stop), so
`--watch 30` on `go_live_prepare`, `production_progress` or `go_live`
follows that work and ends once the step waits for you (#2830).

### Clearing a halted mail sender

System health's **Clear the halt**, in the Mail tile, for a mail sender
halted by a fault that waiting cannot fix, once the cause is fixed (the
[mail-provider outage runbook](stewardship-launch-runbooks.md#mail-provider-outage)
describes when), runs through `post`; `system mail-clear-preview` and
`system mail-clear` are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). System
health shows personal data, so it is read and posted with `--out` from a
full-scope session; no step needs a recent sign-in.

```sh
pk-admin get system_health --out health.json
pk-admin post --from health.json --form clear_preview --out review.json
# Once the mailbox check passed, the preview again offers Confirm:
pk-admin post --from health.json --form clear_preview --out review.json
pk-admin post --from review.json --form clear-halt-confirm-form --out cleared.json
```

The preview asks the mail sender to check that the mailbox still signs in
(unless a check is already running, or one passed in the last five
minutes) and says what is halted, how many emails wait and how many are
not sure they arrived (settle those on Sent mail first). Its Confirm form,
`clear-halt-confirm-form`, is unavailable, with the page's reason, until
the check has passed; `clear-halt-check-form` is Check again. Confirm
records the clear signal and `mail_halt_cleared`, and acknowledges the
halt's own entries in the critical-problems banner, as the page does;
posting the same saved review again returns the first signal. Both mail
senders act on it within about 30 seconds and send one probe email each;
if the fault is still there, sending halts again under a new halt. Read
`get system_health --out FILE` again after about 30 seconds to see the
mail senders (a watch of System health ends after one read unless a backup
or full refresh runs).

### Watching and errors

`get --watch SECONDS` (2 to 300) follows a page only while it shows work
running ([pages and forms](#pages-and-forms-pages-get-post-and-help)),
printing one document per poll, `final` false until the last. It stops with
exit 0 once the work settles, with exit 7 and the last state after
`--timeout` seconds (default and maximum three hours; `watch_timeout`), and
with exit 5 if the session ends.
Ctrl-C (or TERM, or a closed terminal or SSH session) stops the watch inside
the web container too: `pk-admin` sends it SIGINT there, waits up to 10
seconds for that stop and reports it if it fails or finds no watch, shows
the watch's last document (`watch_interrupted`, the last state) if it
arrives within 5 seconds (after Ctrl-C only; a wait given up is also kept
in the wrapper's own log), and exits 130 (131 for
QUIT, Ctrl-\, 143 for TERM, 129 for HUP). A second Ctrl-C meanwhile changes nothing. On a host
without util-linux `setsid -w`, Ctrl-C also ends the docker client at once,
so the watch still stops but its last document is not shown, and a second
Ctrl-C can cut the stop off. If the stop fails, the watch runs until its timeout
or until you revoke the session in Automation access; it changes nothing
meanwhile. Run in the container directly, Ctrl-C stops it with exit 7.
Ctrl-C on any other command ends only `pk-admin`; the command in the
container runs to its end. `--timeout` without
`--watch` is refused. Only the first read records the page's view event in
System logs; the later polls are passive, as a page's own refreshes are.

## Schedule changes

Dates and mail schedules and its New, Edit and Delete run through `get`
and `post`, as the pages run them; `schedule show`, `schedule preview`,
`schedule confirm`, `config request show` and `config request cancel` are
retired ([#2780](https://github.com/epiphany40223/parishkit/issues/2780)).
Any session reads the pages; posting their forms needs a full-scope
session.

```sh
pk-admin get schedule_settings > schedules.json
pk-admin get schedule_edit schedule_id=SCHEDULE_ID > edit.json
pk-admin post --from edit.json --form schedule-entry-form \
    schedule-time=10:30 > review.json
pk-admin post --from review.json --form schedule-review-apply
pk-admin post --from schedules.json --form schedule-actions \
    schedule_id=SCHEDULE_ID --yes
pk-admin get schedule_settings end_date=2054-10-28 > dates.json
pk-admin post --from dates.json --form schedule-dates-form > review.json
pk-admin post --from review.json --form schedule-dates-review-apply
pk-admin get configuration_request request_id=REQUEST_ID --watch 5
```

- **New and Edit scheduled email** (`schedule_new`, `schedule_edit`): the
  form `schedule-entry-form` is the page's Review changes. Its answer is
  the review, with the page's affected work, and its Apply form,
  `schedule-review-apply` (for a new schedule that sends once, the page's
  short confirmation with the same Apply). When an email's send time has
  already passed, the review's `notices` say when it goes out, as on the
  page. When that is right after Apply, Apply needs `--yes` (its form shows
  `confirm`); when the email waits, for example while mail is paused, it
  does not. Inside the campaign wizard a
  Testing draft's New and Edit save directly, as the page does, and the
  form's answer is the saved change. Edit's Delete is
  `schedule-delete-form`, whose review's Apply,
  `schedule-delete-review-apply`, needs `--yes`.
- **Delete** on the list (`schedule-actions`, with each chosen
  `schedule_id`) is a destructive confirmation, so it needs `--yes`.
- **Campaign dates** change on Campaign settings
  ([Campaign settings](#campaign-settings)). A draft's date change that
  moves its schedules is reviewed on Dates and mail schedules with the
  proposed dates in its address (`start_date`, `end_date`, `timezone`), as
  Campaign settings sends a person there; its form is
  `schedule-dates-form` and its review's Apply
  `schedule-dates-review-apply`, which needs `--yes` as New and Edit do
  when the review says that an email goes out right after it.
- **Times.** Send dates and times are read in the form's hidden `zone`,
  which the page draws with the campaign's time zone (a browser fills in
  its own), so give them in the campaign's zone, or give `zone=` with the
  one you type them in.

Apply follows the change to its **Change status** page
(`configuration_request`), as the page does; read it again, or `--watch`
it while the configuration installer applies or refuses the change. Only
your own changes are found. A review lasts fifteen minutes; an expired
one, one the settings or the campaign's sends have overtaken, or one whose
reviewed send time has since passed is refused as on the page (exit 1,
`stale_version`): review again. Posting the same saved Apply again returns
the same change.

Change status offers **Cancel this change** (`change-cancel`, with the
required `reason`) for a live campaign's end-date change that is stuck
before it applied, for example one the configuration installer keeps
failing on. Its confirmation dialog asks about it first, so it needs
`--yes`:

```sh
pk-admin get configuration_request request_id=REQUEST_ID > status.json
pk-admin post --from status.json --form change-cancel reason=- --yes \
    < reason.txt
```

It records your reason and `campaign_end_date_cancelled`; the installer
then restores the previous settings and the change ends Not applied, and
the end date stays as it was. The
[admin portal specification](../specs/stewardship/admin-portal/spec.md#cancelling-a-stuck-end-date-change)
says which changes it accepts.

System logs show each change as the page records it, with `admin_cmd_post`
for each post, attributed to the approving Administrator with the
automation session as its subject. A schedule change creates no
automation notice: notices are for approvals, refused use, access and key
changes, fresh-gated and irreversible actions, and endings.

## ParishSoft refresh

**Refresh now** on the Refresh from ParishSoft page
(`source_refresh`) asks for a full ParishSoft refresh now. Read the page,
then post its form, the one holding the hidden `request_key` (its `id` is
in the page document); it needs a full-scope session and asks for no
confirmation, as the page asks for none. The `refresh start` and `refresh
status` commands are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)).

```sh
pk-admin get source_refresh > refresh.json
pk-admin post --from refresh.json --form FORM_ID
pk-admin get background_task_page task_id=TASK_ROOT_ID
```

The page's request key is drawn with the page, so posting the same saved
page again returns the same refresh and changes nothing. A new request
while a full refresh is already waiting joins that one, as on the page;
while one is running, it queues one full refresh to run after it. The page
shows whether a refresh is running or waiting and the latest full refresh's
facts. If ParishSoft is not configured, or the configured organization
changed, the page refuses the request (exit 3, `unavailable`), as it
reports.

## Sample test emails

**Preview and test email** (`campaign_mail`, for one email revision) shows the
email. While a live campaign's mail is paused, its **Send sample test** sends
one fictional message, only to the Testing recipient, never to a Family. In
Testing the page has no such form, and posting to it is refused
(`not_available`): send a [chosen-Family test](#chosen-family-tests) instead
([#4168](https://github.com/epiphany40223/parishkit/issues/4168)).
The page signs its preview into the send form's hidden `preview_token`, so
posting that form sends what the page showed. Read and post it with `--out` from a full-scope
session; `test sample-preview` and `test sample` are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)).

```sh
pk-admin get campaign_mail revision_id=REVISION_ID --out sample.json
pk-admin post --from sample.json --form FORM_ID --out sent.json
```

Posting the same saved page again sends nothing more. While an earlier
test's outcome is unknown, the form asks you to tick "A previous test may
have arrived; I want to send another test." (`acknowledge_unknown=on`) and
needs `--yes`. An old page, or a test still being sent, is refused
(`stale_version`): read the page again.

## Chosen-Family tests

**Try this email as real Families** (`campaign_mail_families`, named Send to
chosen Families before
[#3227](https://github.com/epiphany40223/parishkit/issues/3227)) renders the current
Testing draft's invitation or reminder for up to ten real Families, with
their real codes and links, and sends it only to the Testing recipient,
never to the Families. It is the test that going live needs. Its check form
(`preview`) takes the DUIDs, one field of up to ten separated by spaces (on
the page it is the hidden list Add a Family and Remove keep), and draws each
Family's status; the send form (`confirm`) takes only the signed review the check drew (there is no
acknowledgement since #3227) and, a privileged action, needs `--yes`. Read
and post them
with `--out` from a full-scope session; `test families-preview`, `test
families` and `test status` are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)).

```sh
pk-admin get campaign_mail_families revision_id=REVISION_ID --out families.json
pk-admin post --from families.json --form preview "families=1234 5678" \
    --out review.json
pk-admin post --from review.json --form confirm --yes --out sent.json
```

The review names each Family and whether it is Ready or can't be tried,
and, when fewer than ten remain, how many more tests may start. Sending it
again sends nothing more. Automation access shows an automation notice and
System logs show `automation_fresh_gate`. An old review, a Family that can
no longer be tested, or too many tests in progress is refused
(`stale_version`): check again.

## Family portal maintenance

**Family portal availability** (`family_portal`) runs through `get` and
`post`; `portal maintenance show` and `portal maintenance set` are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). Any
session reads the page; its Close and Reopen forms need a full-scope
session.

```sh
pk-admin get family_portal > portal.json
pk-admin post --from portal.json --form close \
    "message=We expect to be back by 3 PM." --yes
pk-admin post family_portal --form open --yes
```

The page offers `close` (with the optional `message`) while the portal is
open and `open` while it is closed. The message follows the page's rules:
at most 500 characters and no email address; anything else is the page's
refusal at the field (exit 1, `invalid`). Leave out personal details: the
message is also kept in System logs. Wait about a minute after closing
before changing data, and remember that closing does not stop email, as
the page says. Each switch is a privileged action, so it needs `--yes`:
Automation access shows an automation notice, and System logs show
`automation_fresh_gate` beside the page's own `family_maintenance_started`
or `family_maintenance_ended`. Asking for the state the portal is already
in changes nothing and is the page's refusal: read the page again.

## Pause and resume mail

**Pause and resume mail** runs through `get` and `post`; the `send
controls`, `send pause-preview`, `resume-preview`, `resolve-preview` and
`send confirm` commands are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). The page
shows no Family data, so any session reads it; its previews need a
full-scope session, and record nothing.

```sh
pk-admin get delivery_control > controls.json
pk-admin post --from controls.json --form preview_pause reason=- \
    < reason.txt > preview.json
pk-admin post --from controls.json --form preview_resume \
    "reason=Reminder fixed" > preview.json
pk-admin post --from controls.json --form preview_resolve decision=cancel \
    receipt=yes admin_report=yes "reason=Campaign closed" > preview.json
pk-admin post --from preview.json --form confirm --yes
```

The page offers a preview form only where it offers the button (Preview
resume once a needed sender check has passed; Resolve held messages for a
paused, closed campaign, whose `decision` is `release`, `cancel` or `clear`
and whose ticked message types are its fields). A preview document's
`preview_resolve` form starts from the decision and types just previewed, so
naming one more type adds to them; post from `controls.json` to start afresh.
A preview draws the
page's counts and its confirm form, which is privileged, so it needs
`--yes`; the page then checks everything again and records the control,
and System logs show the page's own events with `automation_fresh_gate`
beside them. A preview's binding lasts five minutes: an out-of-date one
is refused as on the page (exit 1, `stale_version`), so preview again.

## Stop this send

The Mail queue's
[Stop this send](../specs/stewardship/admin-portal/spec.md#stop-this-send)
runs through `post`; `send stop-preview` and `send stop-confirm` are
retired ([#2780](https://github.com/epiphany40223/parishkit/issues/2780)).
It stops the Family send the Family send panel shows, in Testing or
Production. The Mail queue shows Family data, so it is read and posted with
`--out` from a full-scope session.

```sh
pk-admin get mail_queue --out queue.json
pk-admin post --from queue.json --form stop_preview --out stop.json
pk-admin post --from stop.json --form stop_confirm --yes --out stopped.json
```

The queue offers `stop_preview` only while the send shown can be stopped.
While mail is still being prepared after going live, the form is listed as
not available, with the reason, and posting it is refused.
The preview shows the page's counts (emails cancelled now, being handed to
the mail service, not sure they arrived, being prepared, still tried at an
address that refused them for now, and Families with no email planned yet)
and offers `stop_confirm`, a privileged action that needs `--yes`, and `stop_cancel`.
System logs show `family_send_stopped` with
`automation_fresh_gate` beside it. Posting the same saved confirm again
returns the same stop and records nothing. The Families a stop skipped get
nothing more from that send; to email them, use Send to the rest (below).

## Send to the rest

The Mail queue's
[Send to the rest](../specs/stewardship/admin-portal/spec.md#send-to-the-rest)
runs through `post`; `send rest-preview` and `send rest-confirm` are
retired ([#2780](https://github.com/epiphany40223/parishkit/issues/2780)).
It sends a stopped Family send to the Families it skipped, in Testing or
Production, as a schedule change that makes a new send due at once
(an invitation keeps its send time, one minute earlier, so it stays before
every reminder); Families who already got it are not emailed again.

```sh
pk-admin get mail_queue --out queue.json
pk-admin post --from queue.json --form rest_preview --out rest.json
pk-admin post --from rest.json --form rest_confirm --yes --out sent.json
```

The queue offers `rest_preview` on its offer line for the stopped send it
names. The preview shows the new send time and the Families who get it, or
why there is nothing to confirm, and offers `rest_confirm`, a privileged
action that needs `--yes`, and `rest_cancel`. Confirming records the
schedule change, which the configuration installer applies, usually within
a minute; System logs show `family_send_rest_requested` with
`automation_fresh_gate` beside it.

## Pages and emails

**Pages and emails** (`content_catalog`), its content editor
(`content_edit` with `kind=page` or `kind=email` and `slot`, and
`content_revision` with one email's `revision_id`) and **Content
history** (`content_history`, and `content_history_revision` with a
retained `revision_id`) run through `get` and `post`; `content list`,
`content show`, `content history`, `content preview` and `content
confirm` are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). Any
session reads the pages; they need an Administrator, and posting needs a
full-scope session.

```sh
pk-admin get content_catalog tab=emails > catalog.json
pk-admin get content_edit kind=page slot=welcome > editor.json
pk-admin post --from editor.json --form content-form html=- \
    < welcome.html > review.json
pk-admin post --from review.json --form content-review-apply
pk-admin get content_revision kind=email slot=initial \
    revision_id=REVISION_ID > email.json
pk-admin post --from catalog.json --form email-initial-actions \
    revision_id=REVISION_ID --yes
pk-admin get content_history
```

The page has three tabs, chosen by `tab=`: `form` (Family form, also without a
`tab=`), `outside` (Outside the form) and `emails`. An answer has the forms of its
own tab only.

- **The editor.** `content-form` holds the page's or email's fields as the
  editor draws them (`subject`, `html`, `generate_text`, `text`,
  `show_banner` for an email); give only those you change. Outside the
  campaign wizard its Save is the editor's review, with the fictional
  samples and its Apply form, `content-review-apply`; inside the wizard a
  Testing draft's Save records the change directly, as the page does. A
  page or email the campaign does not show, or text the editor refuses, is
  the page's refusal at its field. The review's samples show the plain
  text "Make the plain text from the email text" would save, so a separate
  preview of the HTML is not needed. Delete this email, or Remove this page's
  text, is a form of its own, `content-remove-form`, posted as drawn; its
  review's Apply form, `content-remove-apply`, needs `--yes`.
- **Delete.** Each email table's actions form (`email-SLOT-actions`, with
  each chosen `revision_id`) is the table's Delete, a destructive
  confirmation, so it needs `--yes`. It offers only unused emails; a
  schedule's email and the confirmation email are not offered.
- **Family pages.** Add a page is `content_page_add`, whose form
  `own-page-add-form` takes `title` and `html`. On `content_catalog`'s
  Family form tab, `own-page-rename-own_N` takes a new `title`, and `own-page-delete-own_N` (or
  `own-page-delete-closing`) is posted as drawn. Each answers with its review,
  whose Apply form is `own-page-add-review-apply` for Add a page and
  `page-order-review-apply` for the others; a deletion's needs `--yes`. The order
  can't be changed with `pk-admin`; use the page.
- **"Cannot" boxes.** They are fields of `page-order-form`, on the same tab. Give
  `box` once for each box to keep on (`cannot_attend`, `cannot_serve`,
  `cannot_give`), or `box=` for none, and `attend_page` for the page of "cannot
  attend Mass". The form has three Saves, so add `--submit save=boxes`. It answers with
  its review, as above. Once the campaign is scheduled or live, the form doesn't have
  these fields.
- **The parish's own questions.** They are fields of the same form; add
  `--submit save=questions`. Question 3's are `q3-words`, `q3-page` and
  `q3-mandatory` (`on`, or `q3-mandatory=` for optional), and its choices' `q3-c1`,
  `q3-c2` and on. The last question of the form is an empty one: fill it in to add a
  question, with its `kind` too (`choice`, `tick` or `text`), such as `q4-kind=text`.
  Give the empty choices words to add them. `question_drop=3` deletes question 3, and
  `q3-drop=2` its choice 2. The order can't be changed with `pk-admin`.
- **Content history** lists the campaign's retained pages and emails, and
  the removed ones, as links to their fictional samples. The page of one
  text (`content_history_revision`) links each of its applied versions, and
  each version also has its saved text, with its placeholders.

Each change is a configuration request: Apply (or the direct save)
follows it to Change status, which `get configuration_request
request_id=ID --watch 5` follows while the installer applies it. A
change the page refuses because the campaign moved on or other campaign work
holds it is the page's refusal (exit 1, `stale_version`): read the page
again. While go-live runs, the page and its changes are refused as
`not_available` (`error.reason` `go_live_running`), and reading again doesn't
help. Posting the same saved Apply again returns the same request.

## Campaign images

**Campaign images** (`artwork_settings`) runs through `get` and `post`;
`artwork show`, `artwork remove-preview` and `artwork remove` are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). Any
session reads the page; it needs an Administrator, and posting needs a
full-scope session.

```sh
pk-admin get artwork_settings > images.json
pk-admin post --from images.json --form FORM_ID > review.json
pk-admin post --from review.json --form artwork-review-apply --yes
```

A slot with an image offers **Remove this image**, the form whose hidden
`slot` names it; its answer is the page's review, whose Apply form is
`artwork-review-apply`. It needs `--yes`, and the slot then shows no image
until a new one is uploaded.

## No-reminders WorkGroup

**No-reminders WorkGroup** (`reminder_workgroup`) runs through `get` and
`post`; `workgroup show`, `workgroup preview` and `workgroup confirm` are
retired ([#2780](https://github.com/epiphany40223/parishkit/issues/2780)).
The page shows how many Families Reminders skip, so it is read and posted
with `--out`, from a full-scope session; it needs an Administrator.

```sh
pk-admin get reminder_workgroup --out workgroup.json
pk-admin post --from workgroup.json --form settings-form name=Staff \
    --out review.json
pk-admin post --from review.json --form workgroup-review-apply --out done.json
```

`settings-form`'s `name` is the ParishSoft Family WorkGroup's name, as
ParishSoft shows it; empty names none, so every campaign Family gets the
Reminders. Its Save is the page's review, whose Apply form is
`workgroup-review-apply`. A rename keeps excluding the Families the newest
refresh found in the previous WorkGroup until a refresh reads the new
name, as the page says.

## Campaign settings

**Campaign settings** (`campaign_settings`) runs through `get` and `post`;
`campaign show`, `campaign preview` and `campaign confirm` are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). Any
session reads the page; it needs an Administrator, and posting needs a
full-scope session.

```sh
pk-admin get campaign_settings > settings.json
pk-admin post --from settings.json --form settings-form \
    ministry_leader_roles=Chairperson > review.json
pk-admin post --from review.json --form campaign-review-apply
```

`settings-form` is the page's form, each setting a field by its name, and
only the settings the page leaves open now are offered (a live campaign's
end date, Ministry roles and Ministries, for example). Its Save is
the page's review, whose Apply form is `campaign-review-apply`; inside
the campaign wizard a Testing draft's Save records the change directly,
as the page does. A live campaign's end date is reviewed with the
schedules it moves, and a stuck end-date change is cancelled on its Change
status page ([Schedule changes](#schedule-changes)). System logs show what
the page records: `campaign_end_date_requested` for an end date,
`campaign_ministries_requested` for Ministries.

`ministry_active_roles` lists the roles that count as active in a Ministry, and
a field given on the command line replaces the whole list. So give every role
that counts, each as its own `ministry_active_roles=`; No role given is one
space (`"ministry_active_roles= "`).

## Create the campaign

**Create the campaign** (`campaign_create`) runs through `get` and `post`;
`campaign create-preview` and `campaign create` are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). Its
form, which the page offers only while there is no campaign yet, the
system is in Testing mode and ParishSoft data has been loaded, adds the
deployment's first campaign as a Testing-mode draft, with the default text
for each of its pages and emails. It needs an Administrator and a
full-scope session.

```sh
pk-admin get campaign_create > create.json
pk-admin post --from create.json --form FORM_ID "name=Stewardship 2028" \
    start_date=2027-10-01 end_date=2027-11-30 > review.json
pk-admin post --from review.json --form campaign-create-review-apply
```

The form's fields start with the page's values (the parish's time zone,
Census and Additional information ticked, the default Ministry leader
roles), so give at least `name`, `start_date` and `end_date`. Its answer
is the page's confirmation, whose Apply records the change; follow it on
Change status, then load the campaign's Families on Refresh from
ParishSoft ([ParishSoft refresh](#parishsoft-refresh)). Copying a campaign
has no page: an installation runs one campaign
([One campaign per installation](../specs/stewardship/spec.md#one-campaign-per-installation)).

To start from last year's
[starting file](../specs/stewardship/campaign-setup-file/spec.md#a-new-sites-upload),
upload it first, read what is in it, then get the form again. It is filled in from the
file, and posts which file that was:

```sh
pk-admin get campaign_create > create.json
pk-admin post --from create.json --form campaign-setup-form \
    file=@starting-file.json > kept.json
pk-admin get campaign_setup_upload > in-the-file.json
pk-admin get campaign_create > create.json
pk-admin post --from create.json --form settings-form \
    look_palette=last_year look_logos=last_year > review.json
pk-admin post --from review.json --form campaign-create-review-apply
```

`look_palette`, `look_date_format` and `look_logos` are there for each part that differs
and start with `here`, this site's own. `setup_workgroup=on` takes last year's
No-reminders WorkGroup.

## Share option settings

Parish settings, Ministries and Parish logos are read and changed as pages
([pages and forms](#pages-and-forms-pages-get-post-and-help)):
`pk-admin get parish_settings`, `pk-admin get ministries --out FILE` (with
`tab=leaders` or `tab=by-ministry` for its Leaders tabs; the page shows
people, so only to a file and from a full-scope session) and
`pk-admin get branding_settings`, then `pk-admin post` of their forms
(Parish settings' Save and its review's Apply; Parish logos' upload with
the image as `logo=@PATH`, and its review's Apply). The `parish`,
`ministries` and `branding` commands are retired (#2780).

**Share options** (`share_settings`) runs the same way; `campaign shares`,
`campaign shares-preview` and `campaign shares-confirm` are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). The page
opens only while it may edit the options (an unlocked current Testing
draft with the financial module, or a locked campaign's short labels);
otherwise reading it is the page's refusal.

```sh
pk-admin get share_settings > shares.json
pk-admin post --from shares.json --form FORM_ID \
    "options-0-label=Weekly gift" > review.json
pk-admin post --from review.json --form share-review-apply
```

Its form lists every option as the page's rows: `ORDER` (its position),
`label`, `short_label`, `free_text` (Asks for details) and `DELETE`, each as
`options-N-NAME`. To move an option, give each option whose position changes
its new `ORDER`, since two with one position keep their old order. The last
row is blank: fill in its `label` to add an option, and its `ORDER` to place
it anywhere but last. Its Save is the review, whose Apply form is
`share-review-apply`, and inside the campaign wizard a Testing
draft's Save records the change directly. A label or short label the page
refuses is the page's refusal at that field.

## Integrations

The Integrations pages are read as pages
([pages and forms](#pages-and-forms-pages-get-post-and-help)):
`pk-admin get integrations`, `pk-admin get integration_settings
target=TARGET` (`parishsoft`, `google_workspace`, `email`, `slack`,
`backup` or `backup_key`) and `pk-admin get integration_status
target=TARGET`, the status line a settings page follows while a key change
or a backup folder check runs. To follow one, watch the settings page or
its status line (`--watch 5`): the watch ends once the change or check
is no longer running (#2830). A settings
page's form carries the applied configuration's version in its hidden
`base_digest` field, which `post` sends back as it is. Off-site
backups' **Test access** is that page's form with `--submit action=test`, a
key change line's **Dismiss** its own form, a ParishSoft refresh schedule
change the settings form's Save (with `--yes` on its review's Apply), and
the Backup encryption key page's "I opened the newest backup with the kept
private key" its `backup-key-opened` form. The `integration list`,
`show`, `status`, `schedule-preview`, `backup-probe`, `dismiss`, `key
status` and `backup-key confirm-opened` commands are retired (#2780).

Every settings change is the settings page's own form, posted with
`pk-admin post`: Save, then its review's Apply; Remove, then its review's
Apply; Save with a new key; Finish switching to the new key; and the
Backup encryption key's steps. Each needs an Administrator and a full-scope
session, and each Apply is privileged, so it needs `--yes` (exit 4 and
nothing changed without it): a review's Apply is refused before anything
is sent, and a Save with a new key before the key is staged. A change to Slack (its settings or its
removal), every key replacement, Finish switching and the backup key change
also leave the automation `policy_change` notice on the Admin home page and
alert every Administrator by email and Slack, as for other notification
setting changes. The `integration preview`, `integration confirm`,
`integration key finish-switching-preview`, `finish-switching` and
`replace`, and `integration backup-key challenge`, `preview` and `confirm`
commands are retired (#2779). No key, key file or fingerprint is ever
printed.

### Changing integration settings

```sh
pk-admin get integration_settings target=email --out email.json
pk-admin post --from email.json --form integration-form \
    reply_to=office@example.org --out review.json
pk-admin post --from review.json --form integration-review-apply --yes
pk-admin get integration_settings target=slack --out slack.json
pk-admin post --from slack.json --form integration-remove --out review.json
pk-admin post --from review.json --form integration-review-apply --yes
```

The form's fields are the page's (`delegated_email`; `sender`,
`sender_name`, `reply_to`; `channel_id`; `target`, the Drive folder link;
the ParishSoft refresh schedule's rule rows, as in its Advanced mode). A
field you leave out keeps its saved value. ParishSoft's organization is
chosen once, in setup, and the page refuses another
([#1554](https://github.com/epiphany40223/parishkit/issues/1554)). Save's
answer is the page's review (`--text` prints its words); its Apply records
the configuration request, exactly as the page's Apply does. Follow it with
`pk-admin get configuration_request request_id=REQUEST_ID --watch 5`; the change applies when the
request installs. Repeating the Apply returns the same request and records
nothing new.

### Replacing a key

A settings page's Save with a new key pasted (an API key for `parishsoft`,
the mail service-account key for `google_workspace`, the bot token for
`slack`) is `post` of the settings form with the key in its `candidate`
field, given only with `--secret`:

```sh
pk-admin get integration_settings target=slack --out slack.json
pk-admin post --from slack.json --form integration-form \
    --secret candidate=$HOME/slack-token --yes   # a private file
pk-admin post --from slack.json --form integration-form \
    --secret candidate=- --yes                   # paste, then Ctrl-D
```

The key is never an argument: the wrapper reads it and sends it to the
command on its own line after the session preamble, so it never appears in
the process list, shell history, the command's output, System logs or the
audit trail, and never in the wrapper's work directory.

- `--secret candidate=PATH` reads a regular file you own with no group or
  other permissions (`chmod 600`), at most 128 KiB. In a root shell it must be
  root's: `chown root:root PATH`. A symbolic link, a FIFO, a larger file or a
  file others may read is refused (exit 2) before anything runs. Delete
  the file once the change is done, and keep it in a directory only you can
  write to (your home directory, or one made with `mkdir -m 700`): the shell cannot refuse a symbolic link swapped in at the
  instant between the wrapper's checks and its open. An empty key, or only
  spaces and line ends, is refused (exit 2) and nothing is sent.
- `--secret candidate=-` at a terminal turns echo off, so the key is not
  shown, and reads until you press Ctrl-D at the start of a line (twice in
  the middle of one). If the command ends before it reads the key (Staff is
  `denied`, the session has ended, the web container is down), or what you
  paste is longer than 128 KiB, `pk-admin` says so, keeps echo off and
  waits: finish the paste and press Ctrl-D, and what you pasted is
  discarded. A terminal takes at most 1024 bytes on one line on macOS (4096
  on Linux), and a Google Workspace JSON key's `private_key` line is
  longer, so on a Mac give that key as a file. Never pipe a key from `echo`
  or a variable; piping from a password manager's command is fine.

Settings saved with the key (Slack's `channel_id` when its first token
sets it up) are more `NAME=VALUE` items. The key is sealed for the
integration's own installer and staged exactly as from the page; the
installer checks it with the provider, installs it, and the configuration
switches to it. If the check fails, nothing changes and the current key
stays in use. Follow it with `pk-admin get integration_settings
target=TARGET --watch 5`, which ends once the key change is no longer
running. A key change for the integration still running is refused. Each
post is a new key change: if the outcome is unknown (exit 6), read the
settings page's key change line before you try again.

### Replacing the backup encryption key

The **Backup encryption key** page's three steps, in the same order and
with the same checks as the page and the backup runbook's "Replacing the
key". The parish's trusted key maker makes the new key pair with `openssl`
(version 3.5 or newer) on their own computer first (the backup runbook's
[Making the pair](stewardship-backup-runbook.md#making-the-pair)). Copy its
public key file, `stewardship-backup.pub`, as it is, to a file you own with
mode 600 where you run `pk-admin`; never give this server the private key.

```sh
# LOGIN is the login that copied the file to this server
install -o root -g root -m 600 /home/LOGIN/stewardship-backup.pub /root/stewardship-backup.pub
pk-admin post integration_settings --arg target=backup_key \
    --form backup-key-form --secret public_key=$HOME/stewardship-backup.pub \
    --out step.json
jq -r '.outputs[] | select(.name == "challenge") | .value' step.json
# on the computer that holds the key, run the page's command for it with
# that challenge; it prints a code of 16 hexadecimal digits
pk-admin post --from step.json --form backup-key-proof --secret code=- \
    --out review.json               # type the code, then Ctrl-D (not shown)
pk-admin post --from review.json --form backup-key-review-apply --yes
```

- The public key is read from its file only, as a key file is (at most
  16,384 bytes of it are sent, so the command sees a mistaken private key
  whole). A file that contains `PRIVATE KEY` is refused on this computer
  before anything is sent; the page then refuses a private key's bare
  base64, a text that is not one admitted public key, and the key already
  in use, in its words. The step's document holds the challenge in
  `outputs` and the page's four fixed openssl commands (the backup
  runbook's [proof commands](stewardship-backup-runbook.md#the-proof-commands)).
- The code is read as the page reads it: 16 hexadecimal digits, in any
  case, with spaces or dashes ignored. A refused code is refused at `code`,
  and the same step may be tried again. An expired step, or one made
  before the settings changed, is refused: start again.
- The review shows both fingerprints; its Apply makes the page's
  configuration request. Once the configuration installer applies it,
  every Administrator is told by the page's `backup_key_replaced` security
  event, and the next backup is sealed to the new key. Keep the old private
  key until every backup sealed to it has been deleted by retention, and
  open the next backup with the new private key (see the backup runbook's
  [Replacing the key](stewardship-backup-runbook.md#replacing-the-key)).

No private key, code or pasted text is ever printed or recorded.

### Following a key change and finishing the switch

When a new key is installed but switching to it did not finish (the
settings page's key change line says so), the integration is stopped until
an Administrator finishes the switch. The settings page then offers
**Finish switching to the new key**: post that form, read its review (any
other setting that the switch also changes), then post the review's Apply
with `--yes`:

```sh
pk-admin get integration_settings target=parishsoft --out page.json
jq -r '.forms[] | select(.hidden.action == "finish") | .id' page.json
pk-admin post --from page.json --form FINISH_FORM_ID --out review.json
jq -r '.forms[] | select(.hidden.request_id) | .id' review.json
pk-admin post --from review.json --form APPLY_FORM_ID --yes
```

The review's signed token is the page's own binding (not encrypted): like
the page's hidden form field it includes the new key's fingerprint, so keep
`review.json` private and delete it once used. A switch that would change
the loaded ParishSoft organization is refused with the page's words.
Repeating the Apply returns the same request and records nothing new.

## Past campaigns

**Past campaigns** (`past_campaigns`, Parish data) imports the archive
workbooks of past campaigns for the campaign comparison report
([campaign history](../specs/stewardship/campaign-history/spec.md#command-line),
[#1018](https://github.com/epiphany40223/parishkit/issues/1018)). Its
Review, its dialog's Apply and a year's Remove run through `post`;
`history preview`, `history confirm` and `history remove` are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). The page
needs an Administrator; posting needs a full-scope session. Check files
offline first with `pk-stewardship archive-check`, which needs no session.

```sh
pk-admin get past_campaigns > past.json
pk-admin post --from past.json --form archive-upload \
    file=@stewardship-2025.xlsx --out review.json
pk-admin post --from review.json --form archive-review-dialog-apply \
    --out applied.json
pk-admin post --from review.json --form archive-review-dialog-apply \
    replace=yes --yes --out replaced.json
pk-admin post --from past.json --row 0 --form past-campaign-remove-2025:2 --yes
```

- **Review.** `archive-upload` takes the workbook as `file=@PATH` (the
  wrapper sends it after the preamble) and `keep_family_rows`; untick it
  (`keep_family_rows=`) to keep no Family ids, so the renewal figure is not
  available for that year. The review shows the file's figures, so it is
  posted with `--out`. A refused file is the page's refusal (exit 1,
  `invalid`) naming each problem's sheet, cell and rule, never the cell's
  value. Text values and notes may hold tabs and line breaks but no other
  control character: a carriage return (a Windows line ending pasted into
  a note) is refused at its cell, so replace those line endings before
  importing. Another archive being checked is exit 3 (`unavailable`);
  retry in a minute.
- **Apply.** The review answer's `archive-review-dialog-apply` imports the
  file. A replacement removes the year's earlier import, so its Apply asks
  the page's acknowledgement: the tick box `replace=yes` and `--yes`
  (`acknowledgement`). The same file again is already imported: its review
  offers no Apply. An expired, applied or racing review is the page's
  refusal: review again.
- **Remove.** Each imported year's row has its own Remove form,
  `past-campaign-remove-YEAR:VERSION` (post it with `--row` naming the
  row), a destructive confirmation, so it needs `--yes`; it keeps a
  tombstone, and the file can be imported again. A year changed since the
  page was read is the page's refusal: read it again.
- The page lists each imported year and each removal's tombstone. `history
  list`, which also printed each import's file name and SHA-256 checksum,
  is retired with no replacement (Administrator, 2026-12-07; #2780).

System logs show `campaign_archive_previewed`, `campaign_archive_imported`,
`campaign_archive_replaced` and `campaign_archive_removed` (year, checksum
and counts). Earlier events of the retired commands keep their
`admin_cmd_history_preview`, `admin_cmd_history_confirm` and
`admin_cmd_history_remove`.

## Task retries

A failed task's **Retry** on its Background work page (Family mail
preparation, report email work, the campaign's start or close, or export
file cleanup) runs through
`post`; `task retry` is retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). Fix the
cause first, as the page says.

```sh
pk-admin get background state=failed
pk-admin get background_task_page task_id=TASK_ID > task.json
pk-admin post --from task.json --form FORM_ID
```

The page offers its retry form only when the task can be retried; the
form posts to `retry_family_preparation`, `retry_report_email`,
`retry_campaign_boundary` or `retry_export_cleanup` (its `target.page`) and carries the page's request
key, so posting the same saved form again returns the same retry and
changes nothing. It asks for no confirmation, as the page asks for none,
and needs a full-scope session. The answer is the new retry's task page;
read it again with `get background_task_page task_id=NEW_TASK_ID`. A task
that is no longer the latest failed run of its chain is refused as on the
page (exit 1, `stale_version`).

## Confirmations

No command prompts any more: #2780 retired the last ones, for their
pages' forms. The generic `post` never prompts: a form that needs
confirming needs `--yes` (exit 4 without), and a page's ticked
acknowledgement is one of the form's fields. The page admits you before
anything else, so if your user no longer may do the action (an
Administrator who is now Staff, say), the post is refused (`denied`)
before anything is read or changed.

Since [#1547](https://github.com/epiphany40223/parishkit/issues/1547) no
Admin page asks for a recent sign-in, so a session never stands in for one.
When a session runs one of the privileged actions that once needed one
(pausing or resuming mail, a chosen-Family test, an export of codes or
financial data, the Family portal switch, confirming Production,
withdrawal, key changes), System logs record an
`automation_fresh_gate` event beside the action, and Automation access
shows an automation notice; confirming Production and withdrawal are marked
irreversible and also email and post to Slack.

## Sent mail

Sent mail, a Mail message page and Refused addresses run through `get`
and `post`; the `delivery` commands are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). These
pages show recipients, so each is read and posted with `--out` from a
full-scope session; keep the files private.

```sh
pk-admin get deliveries state=delivery_unknown --out sent.json
pk-admin get deliveries purpose=admin_report start=2026-10-01 \
    zone=America/New_York --out sent.json
pk-admin get delivery message_id=MESSAGE_ID --out message.json
pk-admin post --from message.json --form answer-sent note=- \
    --out answered.json < note.txt
pk-admin post --from message.json --form answer-resend note=- \
    duplicate_acknowledged=yes --yes --out answered.json < note.txt
pk-admin get delivery_refusals duid=1234 --out refusals.json
pk-admin get delivery_refusal refusal_id=REFUSAL_ID --out refusal.json
pk-admin post --from refusal.json --form FORM_ID note=- verified=yes \
    --yes --out cleared.json < note.txt
pk-admin post --from message.json --form FORM_ID address=ADDRESS note=- \
    observed=yes --yes --out reported.json < note.txt
```

Sent mail's filters, sorting and paging are its page's query (`state`,
`purpose`, `mode`, `send`, `recipient`, `start` and `end` with the `zone`
they are days in, `page`, `size`, `sort`), as are Refused addresses'
(`duid`, `sort`).

A Mail message page asks its question and offers one form per answer, with
the id `answer-CHOICE` (as the email's state allows: `answer-sent`,
`answer-resend`, `answer-not_sent` and `answer-unsure` when it is not sure
it arrived; `answer-send_again` and `answer-keep_failed` when it failed;
`answer-try_again` while it is still sending; `answer-reached` and
`answer-not_reached` for a cancelled report email; each posts to
`delivery_resolve` with its `action`), plus the history's note form, and **Report a bounced address**
(the form whose `target.page` is `delivery_bounce_report`) for a
delivered Family email. Each answer takes a `note`; Send it again also
needs the page's duplicate-risk tick, `duplicate_acknowledged=yes`, since
the Family may get the email twice, and loads the web's Family keys for
that one post. A Refused address page offers its verified clearance (the
form whose `target.page` is `delivery_refusal_clear`), which takes a
`note` and the tick `verified=yes`; clear an address only after you
verified it with the Family. A bounce report takes the `address` the
bounce message names, a `note` and the tick `observed=yes`. A form with
such a tick also needs `--yes` (exit 4 without it, and nothing is sent).

The answer to a bulk action on Sent mail is its review, whose Apply form,
`delivery-bulk-review-apply`, takes a `note` and needs `--yes`: Send again and
Try again now (`kind=retry_unsent`, for emails that failed before they were
sent) send up to 100 emails at a time, or as many as a minute allows, and Record as not sent also takes the
tick `checked=yes`.

Every form carries the page's request key, so posting the same saved form
again returns the first result and changes nothing; the page's own
refusals (an email that changed, a stopped send's email, a resend the
campaign's rule refuses) answer as on the page. A retry never changes a
Family's code or link. An invitation or reminder of a send an
Administrator stopped is not sent again; Send to the rest emails the
Families a stop skipped.

## System logs

**System logs** (`logs`) and its download run through `get` and `post`;
`logs list` and `logs export` are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). Log
lines may carry recipients' addresses, so the page is read and posted only
with `--out`, from a full-scope session. Each read records the page's
`system_logs_viewed`, and each download `system_logs_exported`, with the
number of entries.

```sh
pk-admin get logs --out logs.json
pk-admin post --from logs.json --form table-filters event=task_failed \
    --out failures.json
pk-admin post --from logs.json --form table-filters activity=sign_in \
    --out sign-ins.json
pk-admin post --from failures.json --form table-export --submit format=jsonl \
    timezone=America/New_York --out failures.jsonl
```

- **Filters.** `table-filters` holds the page's filters: the level boxes
  (`debug`, `info`, `warning`, `error`, `critical` and `audit`), `activity`
  (the page's Activity choice), `event` (one type, exactly), `text` (the
  page's search phrase), `ministry`, `start` and `end` (days in your
  browser's zone on the page; the form's `zone` keeps the page's), and
  `actor`, `correlation`, `campaign` and `subject` (UUIDs). To follow one
  command's effects, filter on the `correlation_id` its document printed.
  Search text stays in your shell's history, so use `text` only when the
  other filters cannot find what you need. A filter the page refuses is
  its refusal (exit 1, `invalid`); a read stopped by the page's time limit
  is exit 3 (`unavailable`), recorded as a timeout: narrow the filters.
- **Pages.** The table's pager and sort forms post the page's `through`, so
  later pages read the same snapshot and entries written meanwhile never
  shift them.
- **Download.** `table-export` posts the filters the page was drawn with;
  its submitters are the formats (`xlsx`, `csv` or `jsonl`; CSV and XLSX
  have the same columns, under plain headings, while JSON Lines keeps keys
  such as `correlation_id` and leaves `actor_email` empty where CSV and XLSX
  say "System" or "Background worker") and `timezone` the file's times. The view
  answers with the file itself, the newest 10,000 matching entries at most,
  which `--out` writes owner-only, checked against its size and SHA-256.
  Every CSV starts with UTF-8's byte-order mark
  ([shared report behavior](../specs/stewardship/reports/spec.md#shared-report-behavior)),
  so read it as `utf-8-sig`.
  It holds actor email addresses and Family DUIDs, as the page's download
  does: delete it once used.

## Reports

The report pages run through `get` and `post`: the **Response dashboard**
(`response_dashboard`), **Campaign comparison** (`campaign_comparison`,
with `day=N` for Compare on day), **Financial stewardship**
(`financial_report`), **Limitations** (`limitations_report`), **Ministry
requests** (`ministry_report`, whose Stage filter's To enter by hand is the
roster changes to enter), **Families the form cannot open**
(`source_form`) and **Data to fix in ParishSoft** (`parishsoft_fixes`).
Every `report` command is retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)); the
Admin menu that `get index` prints shows which reports the campaign offers
(a greyed-out entry gives its reason). A page that shows Families or
Members is read and posted only with `--out`, from a full-scope session;
its filters (`table-filters`) are posted as the page posts them, and the
page drawn again is the answer. Each read records the page's own "viewed"
event. Data to fix's counts are sentences, which `--text` prints as people
read them.

```sh
pk-admin get campaign_comparison day=12
pk-admin get financial_report --out financial.json
pk-admin post --from financial.json --form table-filters amount=nonzero \
    --out nonzero.json
pk-admin post limitations_report --form table-filters stage=to_handle \
    --out limitations.json
pk-admin post ministry_report --form table-filters stage=to_enter_by_hand \
    --out roster.json
pk-admin get source_form --out source-form.json
pk-admin get parishsoft_fixes --text --out data-to-fix.txt
pk-admin get finish_campaign --text       # what is left after the close
pk-admin post finish_campaign --form campaign-setup-file \
    --out starting-file.json              # next year's starting file
pk-admin post campaign_create --form campaign-setup-form \
    file=@starting-file.json              # on the new site: check and keep it
pk-admin get campaign_setup_upload --text # what is in the kept file
```

What only the retired commands offered went with them, with no
replacement page (Administrator, 2026-12-07): `report participation`'s
email reach counts, `report responses`' activity series, send markers,
lists' lengths and Production or Testing choice, the submitted-date
filters of `report information` and `report census`, and `report
ministry`'s count of one Ministry's join or leave list.

### Review worklists

The review worklists run through `get` and `post`: **Census changes**
(`census_changes`), **Pledges** (`pledges_to_enter`), **Additional
information** (`information_queue`), **Limitations** (`limitations_report`)
and **Ministry requests** (`ministry_report`). `census resolve`, `census
review`, `census edit`, `census resolve-conflict`, `report pledges`,
`export pledges`, `pledges decide`, `information list`, `information
decide` and `limitations decide` are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). Every
worklist shows Families or Members, so it is read and posted only with
`--out`, from a full-scope session; Administrators and Staff decide, and a
Ministry leader decides Ministry requests of the Ministries they lead, as
on the pages.

```sh
pk-admin get census_changes --out census.json
pk-admin post --from census.json --form census-decide-ID \
    --submit decide=accept note="Checked with the Family" --out answer.json
pk-admin post --from census.json --form census-edit-ID value=Patricia \
    --out answer.json
pk-admin post --from census.json --form census-bulk bulk=ignore \
    item=ID:3 item=OTHER_ID:5 --out answer.json
pk-admin post pledges_to_enter --form table-filters stage=to_enter_by_hand \
    --out pledges.json
pk-admin post --from pledges.json --form pledges-decide-ID \
    --submit decide=entered_by_hand --out answer.json
pk-admin post --from pledges.json --form table-export --submit format=csv \
    --out pledges.csv
```

- **A row's decisions.** Each row's decisions are a form of its own,
  `PREFIX-decide-ID` (`census`, `pledges`, `information`, `limitations` or
  `requests`, then the row's id): its hidden fields hold the row's item,
  version and request key, each decision its icons offer is a submitter
  (`--submit decide=accept`, `ignore`, `back_to_review`, `withdraw`,
  `entered_by_hand` or `handled`; a decision in force is undone with
  `back_to_review`), and `note` is the optional note. Undoing a terminal
  step (Entered by hand, Handled, Confirmed, Updated in ParishSoft) needs a
  note, as on the page; without one the page refuses it (exit 1,
  `invalid`).
- **Edit and Entered by hand fields.** A row whose Edit takes a value has
  its own form, `PREFIX-edit-ID`, with the stream's value fields (`value`;
  a pledge's `value_amount`, `value_frequency` and `value_shares`); a
  census New Member's Entered by hand asks for its ParishSoft Member DUID in
  `census-entered-ID` (`value_member`). Edit on a census Conflict accepts
  the change over ParishSoft's current value, as **Use the Family's value
  anyway** did.
- **Bulk.** The bulk bar's form, `PREFIX-bulk`, takes `bulk` (the decision)
  and one `item=ID:VERSION` for each row, from its `item` field's choices
  (the rows on the page read, up to 100), all or none; `bulk_note` is the
  optional note.
- **Add.** Census changes' and Ministry requests' Add is `census-add` and
  `requests-add`, with the Add dialog's fields (`value_field`,
  `value_family`, `value_member` and the value).
- **Outcomes.** A decision answers with the worklist drawn again; its
  notice line is the outcome's message, read as `saved` once the decision
  stands. A row someone else changed first records nothing and says so,
  with the outcome `refused` (exit 1, `stale_version`). Posting the same drawn form again replays its
  request key and returns the first decision (`saved`); the same form with
  another decision is exit 1 (`stale_version`): read the page again. A
  decision the row's stage does not offer is exit 1 (`invalid`).
- **Downloads.** Each worklist's download is its `table-export` form,
  posted with `--out` once its filters are applied (see
  [Limitations download](#limitations-download)).

Each decision records the page's own events in System logs
(`census_change_updated`, `pledge_review_updated`, `information_updated`,
`limitation_reviewed`, `ministry_request_updated`), with the automation
session named.

### Updating ParishSoft

**Update ParishSoft** (`update_parishsoft`) runs through `get` and `post`:
Check ParishSoft, the plan it makes, Update's review and Apply, and Run
again. The `census update-*` commands are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). Only an
Administrator may use the page, with a full-scope session and `--out`, as
it lists Members. While updating ParishSoft is switched off (the
deployment's `parishsoft_publication`, off by default), every form is
unavailable with its reason.

```sh
pk-admin post update_parishsoft --form publication-check-form \
    --out check.json
pk-admin get background_task_page task_id=TASK_ID --watch 5
pk-admin get update_parishsoft --out update.json
pk-admin post --from update.json --form update-offer --out review.json
pk-admin post --from review.json --form update-review-apply --yes \
    --out applied.json
pk-admin post --from update.json --form rerun-offer --out rerun.json
pk-admin post --from rerun.json --form rerun-review-apply --out started.json
```

`publication-check-form` is **Check ParishSoft**; its request key makes a
repeat return the same check. The page drawn again shows the plan's table
and offers **Update N changes** (`update-offer`) or **Run again**
(`rerun-offer`). Each offer's answer is its review, with its Apply form:
`update-review-apply` is privileged, so it needs `--yes` (see
[Confirmations](#confirmations)); `rerun-review-apply` does not. Apply
answers in place with the "started" line, read as `saved`; the same Apply
again returns the same run. A plan that is not the newest check, more than
an hour old, or changed since it was shown is refused with the page's
reason, as are Testing mode, an update already running and other campaign
work holding the campaign. System logs show
`census_publication_preflight_requested`, `census_publication_confirmed`
with the `automation_fresh_gate` event, and
`census_publication_rerun_requested`.

## Report emails

The **Reports and queries › Report emails** page
([report emails](../specs/stewardship/report-emails/spec.md#command-line))
lists the campaign's report emails, their past sends and saved copies, with
each report's row actions; **New report email** and a report's Edit page
add and change them. Every one runs through `get` and `post`; the
`report-email` commands are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)):

```sh
pk-admin get report_emails > reports.json
pk-admin get report_email_edit report_id=REPORT > report.json
pk-admin get report_email_send send_id=SEND --out copy.json
pk-admin get daily_digest_snapshot snapshot_id=SNAPSHOT --out daily.json
pk-admin get weekly_digest_snapshot snapshot_id=SNAPSHOT --out weekly.json
pk-admin post --from reports.json --form report-preview \
    --submit report=REPORT --out preview.json
```

The list and a report's Edit page show no Family data; a saved copy, a
daily or weekly report saved before report emails, and the Preview may, so
they are read with `--out` from a full-scope session. The Preview draws the
report from current data and records `report_email_previewed`, as the
row's does; a saved copy records `report_email_viewed`. The list re-reads
itself in a browser but shows no running work, so `--watch` reads it once:
read it again to see a change.

### The list's row actions

Each row action is a submitter of one of the list's forms, its value the
report's id, so `--submit report=REPORT` chooses the row. A row that cannot
take an action now offers no submitter for it (for example Pause on a
paused report: exit 2, no such submitter).

```sh
pk-admin get report_emails > reports.json
pk-admin post --from reports.json --form report-test --submit report=REPORT
pk-admin post --from reports.json --form report-send-now-REPORT --yes
pk-admin post --from reports.json --form report-pause --submit report=REPORT
pk-admin post --from reports.json --form report-resume --submit report=REPORT
pk-admin post --from reports.json --form report-resume-send \
    --submit report=REPORT --yes
pk-admin post --from reports.json --form report-delete \
    --submit report=REPORT --yes
pk-admin get configuration_request request_id=ID --watch 5
```

- **Send a test to me** (`report-test`, #2036) sends the report as its
  Preview draws it now, only to you (in Testing, to the Testing recipient),
  labeled test in its subject and first line, never a send of the report.
  It reads as `saved` and lands on the list; the message is then on Sent
  mail (`pk-admin get deliveries purpose=admin_report_test --out
  sent.json`). While a test of the report is still on its way to you it is
  refused (`stale_version`); before any ParishSoft data, while the figures
  are being updated, while Production mail is paused or for an archived
  campaign it is refused (`not_available`). It records
  `report_email_test_sent`.
- **Send now** has one form per report, `report-send-now-REPORT`, holding
  the report's revision as the page drew it and the page's command id. Its
  email cannot be recalled, so it needs `--yes` (exit 4 without it). It
  lands on the list naming the request (`requested`), whose status line
  links its saved copy once made. Each report's form has its own command
  id, so one saved list can send several reports; posting the same form
  again is the same request. While another send of the report is being prepared or
  delivered, a newly read list's Send now form is unavailable, with the
  row's reason (exit 1, `not_available`); a saved page whose report
  changed since it was read is refused (`stale_version`). It records
  `report_email_manual_requested`.
- **Pause**, **Resume** and **Delete** record the change as a
  configuration request, which the page then follows (`get
  configuration_request ... --watch 5`). Delete needs `--yes`, as its
  dialog's question is destructive. A send in progress or uncertain blocks
  them, as on the page. A paused report that is owed an email from before the
  pause is offered by the form `report-resume-send` instead of
  `report-resume` when Resume itself sends that email, which cannot be
  recalled, so it needs `--yes`. The page offers a report on only one of the
  two. A saved page's Resume that would now send an email that the page did
  not say it sends, or send it to other people since go-live, is refused
  (`stale_version`): read the list again.

### New and Edit report email

The editor's form, `report-email-form`, holds its recipients, blocks and
time zone as hidden fields the server draws: Edit's from the saved report,
New's from the starting point you name with `start=daily` or
`start=weekly` (the page's **Start from**; plain New draws a blank form,
which has no recipients or blocks to post). The times are read in the
campaign's time zone, the zone the server draws them in. You give the
fields a person types: `name`, `subject`, `time`, the schedule's fields and
so on. Recipients and blocks are the drawn ones: to choose others, use the
page. Its three submitters are **Add the report email** or **Review
changes** (`review=yes`), **Preview** (`render=yes`) and **Send a test to
me** (`test=yes`).

```sh
pk-admin get report_email_new start=weekly > new.json
pk-admin post --from new.json --form report-email-form \
    name="Council report" time=09:00 --submit review=yes > review.json
pk-admin post --from review.json --form report-review-apply \
    after_campaign=yes --yes
pk-admin post --from new.json --form report-email-form \
    name="Council report" time=09:00 --submit test=yes
pk-admin get report_email_edit report_id=REPORT > report.json
pk-admin post --from report.json --form report-skip-form \
    send=SLOT send=SLOT --submit action=skip_preview > skip.json
pk-admin post --from skip.json --form report-skip-review-apply
pk-admin post --from report.json --form report-delete-form > delete.json
pk-admin post --from delete.json --form report-delete-review-apply --yes
```

- Review's answer is the review dialog's: its Apply form
  (`report-review-apply`) applies it as a configuration request. A report
  that sends after the campaign's last day asks for **Send after the
  campaign ends**: give `after_campaign=yes` and `--yes`. A new or changed
  report owed an email for send times already passed needs `--yes` too,
  unless the review's `notices` say that the email waits. A
  refused field is `invalid`, named at its field.
- Send a test to me sends the form as it is, saving nothing but the test;
  it reads as `saved` and lands on the editor again.
- On Edit of a repeating report, **Skip selected sends** and **Send
  selected sends** (`report-skip-form`, `action=skip_preview` or
  `unskip_preview`) take the `send` choices of the Next sends table, one to
  fifty, each once: a skip names sends still ahead, an unskip skipped sends
  still ahead, which then send again. One refused send refuses the whole
  change, and Apply is refused once any reviewed send's time has passed.

## Report exports

A report export (the Response dashboard's **Export**, and the export of
every other report page) is a file the server makes in the background,
which its page follows and then downloads. Every export has one page,
**Report export** (`report_export` with its `request_id`), which runs
through `get` and `post`: `get` reads its state (`--watch` follows it while
it is being made), and its forms are
**Download export** (`export-download`), **Retry export**
(`export-retry`) and **Cancel export** (`export-cancel`). Every `export`
command and the wrapper's `export fetch` are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). An
export page's address holds its id, `/admin/reports/exports/EXPORT_ID/`;
posting a page's export form lands on it, so the landed document's
`page.args.request_id` names it.

```sh
pk-admin post response_dashboard --form participation-download \
    --submit format=csv > landed.json
pk-admin get report_export request_id=EXPORT_ID --watch 5
pk-admin post report_export --arg request_id=EXPORT_ID \
    --form export-download --out participation.csv
pk-admin post report_export --arg request_id=EXPORT_ID --form export-retry
pk-admin post report_export --arg request_id=EXPORT_ID --form export-cancel
```

- **Download** writes the file with `--out`: an owner-only file that is
  never overwritten (a plain name goes in the export directory), checked
  against the size and SHA-256 the command reports, of which only the
  path, size and `sha256` are printed. It records the page's
  `export_downloaded` events, and needs a full-scope session, as every
  download does. A read-only session may read the page.
- **Retry** runs a failed export again once its cause is fixed, under the
  page's own request key, so posting the same saved page again repeats the
  same retry. **Cancel** stops one that is not ready yet. The page offers
  each only while it may act, and while other campaign work holds the
  campaign it says so and offers none: try again later.
- Exports are point-in-time: a ready file can be downloaded for a short
  window, then it is deleted, and an expired export cannot be made again;
  request a new one from current data instead (see
  [point-in-time exports](../specs/stewardship/operations/spec.md#point-in-time-exports)).

The Response dashboard's export form, `participation-download`, offers
CSV, XLSX and PDF; `export create`, with the PNG chart no page offers, is
retired with no replacement (Administrator, 2026-12-07).

### Family-level exports

The exports whose rows name Families and Members are their pages' export
forms, posted with `--out` because the pages show those rows; each lands on
the export's page:

```sh
pk-admin get financial_report --out financial.json
pk-admin post --from financial.json --form table-export --submit format=csv \
    --yes --out landed.json
pk-admin post family_directory --form table-export --submit format=xlsx \
    --yes --out landed.json
pk-admin post timeline --arg family_id=FAMILY_RECORD_ID \
    --form timeline-export --submit format=pdf --yes --out landed.json
pk-admin get campaign_comparison day=8 > comparison.json
pk-admin post --from comparison.json --form FORM_ID --submit format=pdf
pk-admin post past_campaigns --form campaign-archive --yes
```

- **Privileged exports.** The financial export (Financial stewardship),
  the Campaign Family directory's code list and its mail merge, one
  Family's Timeline (its file holds the Family's code) and the campaign
  archive (Past campaigns' **Download campaign archive**, each Family's
  giving) are privileged actions: their forms need `--yes` (exit 4
  without, nothing made), and System logs record `automation_fresh_gate`
  beside the export, with a dashboard notice naming the campaign. A
  read-only session is refused. `export financial`, `export directory`,
  `export postal`, `export family-timeline` and `export archive` are
  retired.
- **Filters.** Each export form posts the filters its page was drawn with,
  so apply them first (`table-filters`) and post the export form from the
  page drawn again. The directory's Include mailing columns box
  (`mailing=yes`) makes its export the postal mail merge, which lists only
  the Families reached by postal mail. Searches stay on the page: what you
  type there names a Family and would stay in your shell's history.
- **Campaign comparison.** Its download form (the one whose target is
  `campaign_comparison_export`) is the Every number table as CSV or XLSX,
  or, as PDF, the summary followed by that table, for the page's comparison
  day (`day=N` on the page for another). The file holds the page's figures
  with the
  [small-count protection](../specs/stewardship/campaign-history/spec.md#pledge-distribution)
  applied, since it leaves the Admin portal. `export comparison` is
  retired.
- **Campaign archive.** One XLSX in the
  [campaign archive format](../specs/stewardship/campaign-history/spec.md#archive-workbook-format),
  partial while the campaign runs (through yesterday) and final once it has
  closed. The form is unavailable, with its reason, before the first day
  has ended or while the figures are calculated. It holds each Family's giving
  and any answers to the parish's own questions, so keep the file only in the
  parish's restricted archive folder.
- **Ministry requests' To enter by hand** (the roster changes to enter) is
  exported from Ministry requests at that Stage (`table-filters
  stage=to_enter_by_hand`, then `table-export`, which writes the file
  itself with `--out`); `report roster` and `export roster` are retired.

Additional information's export is its worklist's `table-export` form,
posted after its Stage filter (`table-filters stage=...`) with a format and,
for each item's workflow history, `history=yes`; the request it makes lands
on the export's page. The file names Families with their phones and emails: keep
it private and delete it once used. `export information`, with its submitted-date
filters, and `export ministry`, one Ministry's join or leave list, are
retired with no replacement (Administrator, 2026-12-07).

```sh
pk-admin post information_queue --form table-filters stage=to_handle \
    --out information.json
pk-admin post --from information.json --form table-export --submit format=xlsx \
    history=yes --out landed.json
```

### Limitations download

The **Limitations** page's download is its `table-export` form, posted
with `--out` as the page draws it (its Show and Stage filters applied
first), which writes the page's file itself; it records the page's
`talents_report_exported`. The file names Families with their phones and emails:
keep it private and delete it once used. `export limitations`, with its JSON Lines, is
retired ([#2780](https://github.com/epiphany40223/parishkit/issues/2780)):
the page's bulk form, `limitations-bulk`, names each answer's
`item:version`, which the bulk form takes (see
[Review worklists](#review-worklists)).

```sh
pk-admin post limitations_report --form table-filters stage=to_review \
    --out limitations.json
pk-admin post --from limitations.json --form table-export --submit format=csv \
    --out limitations.csv
```

### Census changes download

The **Census changes** page's download is its `table-export` form, posted
with `--out` once its filters are applied, which writes the page's file
(CSV, XLSX or PDF) itself and records the page's "downloaded" event.
Administrators and Staff may download it from a full-scope session; a
Ministry leader is refused (`denied`). The file names Families and Members
with their contact details: keep it private and delete it once used.
`export census` and `report census`, with their submitted-date filters and
JSON Lines, are retired with no replacement (Administrator, 2026-12-07).

```sh
pk-admin post census_changes --form table-filters stage=all --out census.json
pk-admin post --from census.json --form table-export --submit format=csv \
    --out census.csv
```

### Saving an export's file

`--out FILE` saves a download (an export page's Download, or a page's own
download such as Limitations' or System logs' export) to the export
directory: `--export-dir DIR`, else `PK_ADMIN_EXPORT_DIR`, else `exports`
in the session directory (`ROOT/run/admin-automation/exports`), which the
wrapper creates owned by you with mode `0700`, for a plain name, or to
the path given. The file has mode `0600`, is never overwritten, and is
checked against the size and SHA-256 the command reports (exit 3 and no
file when they differ: run it again); only its path, size and `sha256` are
printed. The file holds the export's rows, which can include Family names,
addresses, codes and pledges, exactly as the page's download does: delete
it once used.

`pk-admin exports clean` deletes the files the retired `export fetch` left
in the export directory (`EXPORT_ID-FILE_NAME`, and any interrupted
`.EXPORT_ID.partial`) and any interrupted `--out` run's temporary file,
and prints `{"removed": N}`; delete `--out` files yourself.

## Portal users

The Portal users pages are read as pages ([pages and
forms](#pages-and-forms-pages-get-post-and-help)); they show people, so
only to a file and from a full-scope session: `pk-admin get users --out
FILE` (the users; with `tab=leaders` the ParishSoft Ministry leaders
without a user, and with `tab=emails` the Ministry leaders to email, the
page's other tabs) and `pk-admin get user_timeline user_id=ID --out FILE`,
with the Timeline's filters as more `NAME=VALUE` items (`kind`, `start`,
`end` and `zone`). Import Ministry leaders and Email Ministry leaders are
the Users page's `leader-import` (on `tab=leaders`, with `--submit
scope=selected` or `scope=all`) and `leader-emails` (on `tab=emails`)
forms, each followed by its review's Apply. Email Ministry leaders' Apply
needs `--yes`, since it queues email to real people that cannot be
recalled: read its review first. Import Ministry leaders' Apply needs none.
The `users list`, `users timeline`, `users import-leaders` and `users
email-leaders` commands are retired (#2780); so is `users preview-upgrade`,
since every deployment past initial setup holds users and the operator's
`pk-stewardship upgrade-users --preview` keeps that preview ([users
upgrade](../specs/stewardship/operations/spec.md#users-upgrade-from-sign-in-rules)).

New user and Edit user are their pages' forms: `get user_new` (or `get
user_edit user_id=ID`) to a file, `post --from` it `--form
user-entry-form` with `email=`, `name=` and `role=` (`administrator`,
`staff` or `ministry_leader`), then its review's `user-review-apply`. A
deletable row of the users table has its own Delete form,
`user-delete-ID`, posted with `--table users --row N` and `--yes`
(the reader's own row and the only Administrator's have none). Each is
the page's own configuration request; a change that grants Administrator,
or demotes or deletes an Administrator, also leaves the automation
`policy_change` notice and alerts every Administrator. The `users
preview` and `users confirm` commands are retired (#2779).

```sh
pk-admin get users --out users.json
pk-admin post --from users.json --table users --row 3 \
    --form user-delete-ID --yes
```

## Ministry follow-up

The follow-up queue is **Ministry requests** (`ministry_report`), and each
request's page is `ministry_followup_item` (`request_id=ID`), with its
contact details and follow-up history; an Additional information request's
page is `information_item` (`item_id=ID`). The `followup` commands
(`list`, `show`, `update`, `bulk`, `roster-entered`, `roster-bulk`,
`information-show`, `information-update` and `export`) are retired
([#2780](https://github.com/epiphany40223/parishkit/issues/2780)). Every one
of these pages names Members, so each is read and posted only with
`--out`, from a full-scope session.

```sh
pk-admin post ministry_report --form table-filters stage=to_review \
    --out requests.json
pk-admin get ministry_followup_item request_id=ID --out request.json
pk-admin post --from request.json --form followup-form --submit then=save \
    state=in_progress contact_channel=phone contact_date=2054-10-05 \
    "contact_time=2:30 PM" notes=- < notes.txt --out saved.json
pk-admin post --from request.json --form followup-roster-mark \
    --out marked.json
pk-admin post --from request.json --form followup-roster-clear \
    note="Marked by mistake" --out cleared.json
pk-admin post --from requests.json --form table-export --submit format=csv \
    --out requests.csv
pk-admin post ministry_report --form table-filters stage=to_enter_by_hand \
    --out entry.json
pk-admin post --from entry.json --form table-export --submit format=typing \
    --out to-type.pdf
pk-admin get information_item item_id=ID --out information.json
```

- **Follow-up.** `followup-form` is the request's **Save follow-up**
  (`--submit then=save`) or **Save and next** (`--submit then=next`): its
  `state`, its `outcome` with `state=resolved`, `notes`, and a contact
  attempt (`contact_channel` with `contact_date` and `contact_time`). The
  contact time is read in the zone the form holds, the campaign's, since
  `post` runs no page script. It is drawn only while the request is still
  to review; a decided request is decided again on Ministry requests.
- **Decisions.** Accept, Edit, Ignore and Back to review, and the bulk
  outcomes, are Ministry requests' row and bulk forms (see
  [Review worklists](#review-worklists)).
- **Entered by hand.** A join or leave resolved as joined or leave
  confirmed takes the mark: `followup-roster-mark` sets it, and
  `followup-roster-clear` is its Back to review, which needs `note`. Many at
  once are Ministry requests' bulk Entered by hand, at its To enter by hand
  Stage.
- **Additional information.** Its decisions are the Additional information
  worklist's (see [Review worklists](#review-worklists)); a request's page
  is read only.
- **Export these requests.** Ministry requests' `table-export`, posted with
  `--out` once its filters are applied; a PDF holds at most 1,000 requests.
  For Staff and Administrators, `format=typing` gives the
  [List for typing](../specs/stewardship/reports/spec.md#list-for-typing), a PDF
  of the requests still to enter by hand. While the filters show none of those,
  the form has no such button.

Each change records the page's own events in System logs
(`ministry_request_updated`, `ministry_roster_entered`), with the
automation session named.

## Output changelog

- `pk-help/1` (#3805): additive. `topics` lists the help centre's topics, which
  was empty, beside `usage`, and `help TOPIC` prints one, which was exit 2.
- `pk-page/1` (#4122): a change of meaning, kept on version 1. A `post` that
  sends a failed email again while a change to the campaign's email waits to be
  applied is refused as `not_available`, with the new reason `change_waiting`;
  for a report's email it was `stale_version`. A report's email that is Not sure
  it arrived is no longer refused for such a change.
- `pk-page/1` (#4129): a change of meaning, kept on version 1. A report's Send
  now, and the retry of a failed Family or report preparation, are refused in the
  same way (`not_available`, reason `change_waiting`), and so is a bulk
  Continue. Once the change is overdue, the forms of Send now and of the retries
  have a new field, `despite`, which names it; a saved page without it is refused
  (`stale_version`). Send now of a report that is about to lose a recipient is
  refused for as long as that change waits, in Production.
- `pk-page/1` (#4123): a change of meaning, kept on version 1. While
  Production mail is paused, a scheduled report's email that is Not sure it
  arrived can't be sent again: its page draws that answer unavailable, and a
  `post` of it is refused (`stale_version`, with the new reason
  `report_paused`). Record it as not sent; the resume makes the report again.
  Gone since #4128: that `post` is accepted again, and nothing gives the reason
  `report_paused` any more.
- `pk-page/1` (#4137): a change of meaning, kept on version 1. In Production a
  `post` that sends a failed report email again is refused as `not_available`, with
  the new reason `recipient_leaving`, while a change to the report or to Users that
  takes its recipient off the report, or deletes it, waits to be applied. A bulk review
  leaves such emails out and says how many; with no other email it is refused in the
  same way. Since #4144 the same holds for sending again a report email that is Not
  sure it arrived; the answers that settle it are accepted as before.
- `pk-page/1` (#4139): a change of meaning, kept on version 1. The Mail queue
  offers `stop_preview` too while all that is left of a send are emails still
  tried at an address that refused them for now, and the preview counts them.
- `pk-page/1` (#4143): a change of meaning, kept on version 1. A failed
  reminder can't be sent again once a later reminder reached the Family, or may
  have: its page draws that answer unavailable, Sent mail gives it no box, and a
  `post` of it is refused (`stale_version`, with the new reason
  `later_reminder`).
- `pk-page/1` (#4454): a change of meaning, kept on version 1. A failed Production
  invitation can't be sent again once a newer one was made for the Family: its page
  draws that answer unavailable and links the newer one unless that was cancelled,
  Sent mail gives it no box, and a `post` of it is refused (`stale_version`, with
  the new reason `newer_invitation`).
- `pk-page/1` (#4456): a change of meaning, kept on version 1. Sent mail's
  `state=needs_attention`, and Finish the campaign's count of it, leave out a failed
  Production invitation while a newer one for the Family was delivered, is on its way
  or is listed itself. `state=permanent_failure` still lists it.
- `pk-page/1` (#4372): additive. A preview that Pause and resume mail can't make now
  is still `stale_version`, now with the reason `expired_preview`: the answer is the
  page itself, which says why.
- `pk-page/1` (#4372): a change of meaning, kept on version 1. A key page's `post`
  more than an hour after the page was read is refused as `stale_version`, with the
  reason `stale_page`, where it was `invalid`: read the page again.
- `pk-page/1` (#4296): additive. A Confirm on Pause and resume mail whose preview
  no longer holds is still `stale_version`, now with the reason
  `expired_preview`: read the page again, which says whether to preview again.
- `pk-page/1` (#4296): a change of meaning, kept on version 1. A `post` that sends
  again an email that can't be sent now, for example while mail is paused, is
  refused as `not_available`, with the new reason `send_again_unavailable`, where
  it was `denied`.
- `pk-page/1` (#4296): additive. An answer about an email that changed is still
  `stale_version`, always with the reason `stale_page`.
- `pk-page/1` (#4302): a change of meaning, kept on version 1. While go-live runs,
  a `get` or `post` of Share options, Dates and mail schedules, Pages and emails or a
  report email's change is refused as `not_available`, with the reason
  `go_live_running`, where it was `stale_version`.
- `pk-page/1` (#4186): a change of meaning, kept on version 1. While go-live runs,
  a `get` of Preview and test email (`campaign_mail`) is refused as `not_available`
  where it was `stale_version`: reading it again doesn't help until go-live is
  stopped.
- `pk-page/1` (#3805): a change of meaning, kept on version 1. A `get` that
  gives a page a query parameter the page never looks at is exit 2
  (`usage`), with the names it looked for in `error.detail`, where the name
  was ignored and the page printed with exit 0. The few retired names under
  [Pages and forms](#pages-and-forms-pages-get-post-and-help) are still
  ignored.
- `pk-page/1` (#3779): a change of meaning, kept on version 1. On Report
  emails, a Resume that itself sends an email owed from before the pause is
  offered by the new form `report-resume-send`, which needs `--yes` (exit 4
  without it), and not by `report-resume` (exit 2, no such submitter). A
  saved page's Resume that would send what the page did not say is refused
  (`stale_version`). A change of a paused report no longer sends anything, so
  it needs no `--yes` for an email that it owes.
- `pk-page/1` (#3776): a change of meaning, kept on version 1. More Applies
  that send an email at once now say so in the review's `notices` and need
  `--yes` (exit 4 without it): a new text on Pages and emails for an
  invitation or reminder whose send time has passed and that some Family is
  still owed (`content-review-apply`), and an edit of a report email, changed
  dates or a live campaign's new end date (`campaign-review-apply`) that leaves
  a report email owing one for send times already passed. A new report email
  whose email waits, for example while mail is paused, no longer needs `--yes`,
  nor does an edit that cancels a failed email that is not made again, such as
  a failed Send now.
- `pk-page/1` (#3772): a change of meaning, kept on version 1. The Apply of a
  review that says an email goes out at once now needs `--yes` (exit 4
  without it): New, Edit or a date change that leaves an invitation or
  reminder whose send time has passed and that nothing holds, a new report
  email whose send times have passed, and a report email's change that
  cancels its failed email and may send it again. Its form shows
  `confirm: destructive`. A review saved before the upgrade still posts
  without `--yes`, so review again.
- `pk-page/1` (#3762): a change of meaning, kept on version 1. Four forms
  that ask for a tick now also need `--yes` (exit 4 without it): a sample
  test after one whose result is unknown, a resend that may arrive twice, a
  refused address's clearance and a bounce report. So do five review
  Applies that ask for no tick: Sent mail's bulk Send again, and those that
  delete a schedule or reminder series, delete an email or remove a page's
  text, delete a report email and remove a campaign image. A page saved
  before the upgrade still posts without `--yes`, so read it again. A `get`
  the page refuses is `invalid` for a value it cannot read, `not_available`
  for a page that is unavailable (one the menu greys out, Create the
  campaign when no first campaign can be created, an export whose Testing
  rehearsal has ended) and `stale_version` for data that changed, where each
  was `denied`.
- `pk-page/1` (#3754): a change of meaning, kept on version 1. A `post`
  that meets an outage inside the page's view is exit 6
  (`outcome_unknown`), where it was exit 3, unless nothing can have
  changed, as in a report's filters or download; an out-of-date page that
  draws its refusal in place is `stale_version`, where it was `denied`; and
  an empty `--secret` is exit 2. On `stale_version`, read the page again and
  check that the form is still offered; do not repeat the step blindly.
  Held emails' forms for each send have ids of their own
  (`restore-group-assume-ID` and `restore-group-resend-ID`, named with
  `--row`), and its decisions can be made. After a restore, pair again once
  an Administrator has released the site in a browser.
- `pk-admin/1` (#2548): a deliberate change of meaning, kept on version 1.
  `integration backup-key challenge` takes an ML-KEM-1024 public key (the
  PEM `openssl` wrote), its `challenge` is an encapsulation to that key,
  and it gains `commands`, the four fixed `openssl` commands; `preview`
  takes the code one of them prints, 16 hexadecimal digits.
- `pk-admin/1` (#2563): a deliberate change of meaning, kept on version 1.
  `send rest-preview` and `send rest-confirm` of an invitation give it a
  send time one minute before its own, not now, and no longer refuse it
  (`rule`) once a reminder's time has passed; `nobody` also covers a
  campaign whose end has passed. `delivery resolve` and `delivery resend`
  gain the refusal reason `invitation_after_reminder` (`stale_version`),
  which `delivery show` also reports.
- `pk-admin/1` (#2546): additive. `send rest-preview` (full scope, no
  event) and `send rest-confirm --token TOKEN|-` (full scope, fresh-gated
  and prompting, recording `admin_cmd_send_rest_confirm`), the Mail
  queue's Send to the rest. The `send_stopped` refusal's message names it.
- `pk-admin/1` (ADM-11 PR 2): the first version, with the session commands.
- `pk-admin/1` (#531): additive. `send stop-preview` (full scope, no
  event) and `send stop-confirm --token TOKEN|-` (full scope, fresh-gated
  and prompting, recording `admin_cmd_send_stop_confirm`), the Mail
  queue's Stop this send. `mail queue` and `send history` sends gain
  `stopped` and `stopped_at`. `delivery resolve` and `delivery resend`
  refuse a resend of a stopped send's email: `stale_version`, with the
  reason `send_stopped`.
- `pk-admin/1` (ADM-11 PR 3a): additive. The status commands above,
  `watch` and `arguments` in each catalog entry, and the error code
  `watch_interrupted`.
- `pk-admin/1` (ADM-11 PR 3b): additive. `go-live readiness` and
  `go-live progress`.
- `pk-admin/1` (ADM-11 PR 4): additive. `schedule preview`,
  `schedule confirm` and `config request show`, the first three-word
  command, `error.fields` on an `invalid` change, and `error.request_id`
  on an unknown outcome.
- `pk-admin/1` (#621): a deliberate change of meaning, kept on version 1.
  `sessions` lists live sessions only unless `--include-ended` is given
  (it listed ended ones of the last 30 days too), and its `ended_at` is an
  expired session's deadline (it was null; a revoked session's is still
  its revocation time). It mirrors Automation access, and its only readers
  are Administrator-run assistants. `--sort` is additive.
- `pk-admin/1` (#510): additive. `status` `source` gains `full_started_at`,
  `data_as_of`, `connection`, `connection_at`, `overdue_full_at`,
  `out_of_date` and `held_for_send`.
- `pk-admin/1` (#630): a change of meaning, kept on version 1. A quick
  update that found nothing new is recorded instead of promoted, so
  `status` `source` `refreshed_at` (the current snapshot's promotion time)
  no longer moves on an empty quick update; it moves only when new data is
  promoted. `delta_succeeded_at` and `connection_at` still move on every
  quick update that ParishSoft answered, so a reader that used
  `refreshed_at` as "ParishSoft answered recently" should read
  `connection_at` instead.
- `pk-admin/1` (ADM-13 PR 2b, #530): additive. `system health`, with
  `--watch`.
- `pk-admin/1` (ADM-13 PR 3b, #530): additive. `system backup-now`
  (keyed, fresh-gated, always prompts), and `system health`'s
  `backup_request` with the newest request's state.
- `pk-admin/1` (#1214): additive. Each `system health` problem gains
  `severity` (`error` or `warning`) and `tiles` (the System health tiles
  that show it, in page order: `mail`, `source`, `backups`, `debug` or
  `version`).
- `pk-admin/1` (ADM-11 PR 9a): additive. `task retry`, the first command
  that takes `--request-key`, and `error.request_id` on its unknown
  outcome, holding the key.
- `pk-admin/1` (ADM-11 PR 6a): additive. `refresh start` and
  `refresh status`; `status` `source` gains `late_minutes`, `resume_at`
  and `catching_up`.
- `pk-admin/1` (#686): a deliberate change of meaning, kept on version 1.
  A `system health` problem names its processes in `subjects` (a list of
  `service`, `process` and `target`) instead of its own `service`,
  `process` and `target`, and a condition in several processes (debug
  logging, a stopped or silent service, a halted or outage-paused mail
  sender) is one problem. The command was days old, and its only readers
  are Administrator-run assistants.
- `pk-admin/1` (ADM-11 PR 5): additive. `--yes` on prompting commands,
  the catalog's `prompts` flag in use, and exit 4 (`confirmation_required`)
  when a prompt is not answered.
- `pk-admin/1` (ADM-11 PR 6b): additive. `test sample-preview` and
  `test sample`, which prompts while an earlier test's outcome is unknown.
- `pk-admin/1` (ADM-11 PR 6c): additive. `test families-preview`,
  `test families` (fresh-gated, always prompts) and `test status`.
- `pk-admin/1` (ADM-11 PR 9b): additive. `delivery list`,
  `delivery show`, `delivery resolve`, `delivery refusals` and
  `delivery refusal-show`.
- `pk-admin/1` (ADM-11 PR 8a): additive. `logs list` and `logs export`,
  the first command that streams a file (its document on standard error),
  and `streams` in each catalog entry.
- `pk-admin/1` (ADM-11 PR 8b): additive. `export create`, `export status`,
  `export cancel`, `export retry`, `export regenerate` and
  `export download --stream`; the wrapper's `export fetch` and
  `exports clean`.
- `pk-admin/1` (ADM-11 PR 8c): additive. `report list`,
  `report participation`, `report responses`, `report financial`,
  `report talents`, `report information` and `report ministry`.
- `pk-admin/1` (ADM-11 PR 8d): additive. `digest daily`,
  `digest weekly` and `digest weekly-request`, which prompts (or takes
  `--yes`).
- `pk-admin/1` (ADM-11 PR 8e): additive. `export financial`,
  `export information`, `export ministry` and `export ministry-packet`
  (removed by #2394).
- `pk-admin/1` (ADM-11 PR 8f): additive. `export directory` and
  `export postal`.
- `pk-admin/1` (#817): additive. `test families-preview --names` with
  `--timezone`, and its `export` field (null without `--names`).
- `pk-admin/1` (#966): additive. `test families-preview --names --format`
  (`csv`, the default, `xlsx` or `pdf`), and `logs export --format xlsx`.
- `pk-admin/1` (ADM-11 PR 9c): additive. `delivery resend` and
  `delivery refusal-clear`, which prompt. `delivery show`'s `actions` may
  now include `resend` (it listed only `delivery resolve` actions); an
  offered `resend` is `delivery resend`.
- `pk-admin/1` (#944): additive. `config request cancel`, which prompts.
- `pk-admin/1` (#931): a change of meaning, kept on version 1.
  `delivery list --sort` follows the reworked Sent mail page: the
  Family DUID token is `duid` (it was `recipient`, which is now refused),
  the new `name` sorts by the Family's name from the latest ParishSoft
  data, and the default is `-changed`, the latest change first (it was
  `-created`, the newest email first; `--sort=-created` still gives that
  order). The document's fields are unchanged. Its only readers are the
  Administrator and the operator, and the Administrator keeps no legacy
  forms (the
  [exception](../specs/stewardship/admin-automation/spec.md#output-documents)
  records why).
- `pk-admin/1` (#935): additive. `delivery refusals --sort name`, by the
  Family's name, as the Refused addresses page.
- `pk-admin/1` (#1004): additive. Each `delivery list` row has
  `refused`, the email's unresolved refused-address count that Outgoing
  mail shows. `delivery show` is unchanged.
- `pk-admin/1` (ADM-11 PR 7a): additive. `portal maintenance show` and
  `portal maintenance set` (fresh-gated, always prompts).
- `pk-admin/1` (ADM-11 PR 8d follow-up): additive. `digest list
  [--requested KEY]`, the Emailed reports page's lists (any session, no
  event).
- `pk-admin/1` (#463): additive. `report source-form`, System health's
  Families the form cannot open, by DUID (any session, Administrators
  only, the page's event).
- `pk-admin/1` (#463): additive. `files list`, the Hosted files page's
  library and each file's uses (any session, Administrators only, no
  event).
- `pk-admin/1` (#463): additive. `files delete` and `files rename`, the
  Hosted files page's Delete and Edit (full scope, Administrators only, not
  fresh-gated; `files delete` prompts; their events).
- `pk-admin/1` (#970): a deliberate change, kept on version 1.
  `report talents` is now `report limitations`, with no alias, because the
  Family form no longer asks for talents and the report is Limitations. Its
  document drops `collects_talents`, `members` and `talents`, and keeps
  `campaign_id`, `cannot_serve` and `cannot_attend`. It still records
  `talents_report_viewed`, the event its page records. No other command
  changes, and the only readers are Administrator-run assistants; a script
  that ran `report talents` now gets a `usage` error (exit 2).
- `pk-admin/1` (#966): a deliberate change, kept on version 1.
  `logs export --format csv` and `--format xlsx` write the page's file,
  whose column headings are now plain names (`Time`, `Source`, `Level`,
  `Type`, `Actor`, `Actor identifier`, `Correlation identifier`,
  `Campaign identifier`, `Subject identifier`, `Recorded detail`) in the
  same order; they were the snake_case keys. JSON Lines keys are
  unchanged, as are the command's options and its document. The only
  readers are Administrator-run assistants; a script that reads the CSV by
  heading must use the new names.
- `pk-admin/1` (#932): a deliberate change, kept on version 1. The file
  `test families-preview --names` writes now has the columns `Family`, then
  `Family DUID`, in the page's order; they were `Family DUID`, then
  `Family name` (the heading is now `Family`, as on every Admin table).
  `export ministry --ministry N --requests join` or `leave` writes the
  page's list order: `Member`, `Member DUID`, `Status` (it was `State`),
  `Outcome`, the contact columns or `Current Ministry role`, and
  `Submitted` last (it was fourth). Its `Ministry DUID` column moved to the
  report information, beside `Ministry`, since a list is always one
  Ministry's. The commands' options and documents are unchanged, and the
  only readers are Administrator-run assistants; a script that reads these
  files by position or by the old headings must change.
- `pk-admin/1` (#952 slice 2): additive. `users list` and
  `users preview-upgrade`.
- `pk-admin/1` (#952 slice 5): additive. `users preview` and
  `users confirm`. Each ParishSoft Name lookup a preview makes is audited
  and counts toward the Administrator's 60 lookups an hour; past that the
  preview exits 3 with `unavailable`. When the database refuses the lookup
  for the command session (ended, begun before a recovery, or its user no
  longer an Administrator), the preview exits 5 with `session_ended`.
- `pk-admin/1` (#952 slice 6): additive. `users import-leaders --preview`
  and `--confirm`. A session the leaders definer refuses is exit 5
  (`session_ended`), as for the Name lookup.
- `pk-admin/1` (#463, ADM-11 PR 8h): additive. `export exact create`
  (full scope; its event), `export exact status` (any session, `--watch`,
  no event), `export exact cancel` and `export exact retry` (full scope;
  their events), the Participation page's exact export and its status
  page's buttons.
- `pk-admin/1` (#1011): additive. `report data-to-fix`, Data to fix in
  ParishSoft's section counts (any session, Administrators and Staff, the
  page's event).
- `pk-admin/1` (ADM-13 PR 2c, #530): additive. `system health` gains
  `daily_sent` and `daily_limit`.
- `pk-admin/1` (#530): additive. `system health` gains `daily_resume_at`.
- `pk-admin/1` (ADM-13 PR 6b, #530): additive. `system debug-off` (keyed,
  fresh-gated, always prompts), and `system health`'s `debug_switch` with
  the newest debug-off switch.
- `pk-admin/1` (ADM-13 PR 5b, #530): additive. `system
  refresh-accept-preview` and `system refresh-accept` (fresh-gated, always
  prompts), and `system health`'s `drop_acceptance`.
- `pk-admin/1` (ADM-13 PR 5c, #530): additive. `system
  refresh-accept-preview` gains `examples`, the example Family DUIDs of each
  failing count, without names.
- `pk-admin/1` (ADM-13 PR 6c, #1207): additive. `system debug-allow`
  (Testing only, fresh-gated, always prompts).
- `pk-admin/1` (#1018): additive. `history list`, `history preview -`
  (the workbook on standard input), `history confirm` (prompts for a
  replacement) and `history remove` (prompts), the Past campaigns page's
  actions ahead of the page (Administrators only; their events).
- `pk-admin/1` (#463, ADM-11 PR 8g): additive. `export family-timeline`
  (full scope, Administrators only, fresh-gated, prompts; its event).
- `pk-admin/1` (#558): a change of meaning, kept on version 1. The
  information and Ministry report dates are now days in the viewer's time
  zone, as on their pages: `report information` and `report ministry` take
  `--zone`, required with `--start` or `--end` (without it they are exit 1,
  `invalid`), and their `filters` gain `zone`; the information and
  Ministry exports need `--filter zone=…` with dates. Their only readers
  are Administrator-run assistants.
- `pk-admin/1` (#1018): additive. `report comparison [--day N]`, the
  Campaign comparison page's figures (any session; its event), with the
  small-count protection.
- `pk-admin/1` (#463): additive. `content list` and `content history
  [--revision ID]`, the Pages and emails and Content history pages' reads
  (any session, Administrators only, no event).
- `pk-admin/1` (#463): additive. `report roster [--show todo|all]
  [--ministry DUID]`, the Roster changes to enter list's counts (any
  session, Administrators and Staff, the page's event).
- `pk-admin/1` (#463): additive. `report census [--status S] [--history]
  [--route R] [--kind K] [--start DATE] [--end DATE] [--zone ZONE]`, the
  Census changes list's counts (any session, Administrators and Staff,
  the page's event); `report list` offers it.
- `pk-admin/1` (#1018, slice 6): additive. `export comparison [--day N]
  --format csv|xlsx|pdf --timezone ZONE`, the Campaign comparison page's
  download (full scope; `campaign_comparison_exported` and
  `admin_cmd_export_comparison`).
- `pk-admin/1` (#1018 part (a)): additive. `export archive`, Past
  campaigns' Download campaign archive (full scope, fresh-gated;
  `campaign_archive_exported` and `admin_cmd_export_archive`).
- `pk-admin/1` (#1018, slice 7): additive. `schedule show` lists each
  schedule's `comparison`, and a `schedule preview` change document may set
  a daily digest's `comparison`; `digest daily` prints its retained
  `comparison` section (or null).
- `pk-admin/1` (#1126): a deliberate removal, kept on version 1.
  `export ministry` no longer exports the campaign-wide summary, which the
  Ministry requests page no longer offers: `--ministry` and `--requests`
  are both required, and without them the command is exit 1 (`invalid`).
  One Ministry's join and leave lists are unchanged. The only readers are
  Administrator-run assistants.
- `pk-admin/1` (#463): additive. `parish show`, `ministries list`,
  `branding show` and `campaign shares [--campaign ID]`, the Parish
  settings, Ministries, Parish logos and Share options pages' reads (any
  session, Administrators only, no event).
- `pk-admin/1` (#463): additive. `parish preview` and `parish confirm`,
  the Parish settings page's Review and Apply (full scope, Administrators
  only); `parish confirm` records `admin_cmd_parish_confirm`.
- `pk-admin/1` (#463): additive. `artwork show`, the Campaign images
  page's read (any session, Administrators only, no event).
- `pk-admin/1` (#463): additive. `events list` and `events acknowledge
  (--security EVENT_ID | --critical TOKEN|-)`, the Admin home page's
  security events and critical problems and their Acknowledge buttons
  (Administrators only; the list on any session with no event, the
  acknowledgement on a full-scope session with
  `admin_cmd_events_acknowledge`).
- `pk-admin/1` (#463): additive. `content show {page,email} SLOT
  [--revision ID] [--default]`, the content editor's read of one page's or
  email's text (any session, Administrators only, no event).
- `pk-admin/1` (#463): additive. `send controls`, the Pause and resume
  mail page's read (any session, Administrators only, no event).
- `pk-admin/1` (#463): additive. `census resolve PROPOSAL_ID --action
  entered|ignored|reopened --expected-version VERSION [--note TEXT|-]
  [--request-key KEY] [--yes]`, a Census changes row's Record outcome (full
  scope, Administrators and Staff, Reopen for Administrators only;
  `--action entered` prompts; `census_change_updated` and
  `admin_cmd_census_resolve`).
- `pk-admin/1` (#463): additive. `export census [--status S] [--history]
  [--route R] [--kind K] [--start DATE] [--end DATE] [--zone ZONE]
  [--format csv|xlsx|pdf|jsonl] [--timezone ZONE]`, the Census changes
  page's download (full scope, Administrators and Staff, the page's
  event), streamed as `logs export` is; its `jsonl` format adds each
  change's `proposal_id`, `version` and `actions`.
- `pk-admin/1` (#463): additive. `artwork remove-preview SLOT` and
  `artwork remove SLOT`, Campaign images' Remove this image and its Apply
  (full scope, Administrators only); `artwork remove` records
  `admin_cmd_artwork_remove`.
- `pk-admin/1` (#463): additive. `workgroup show`, `workgroup preview
  (--name NAME | --clear) --expected-version VERSION` and `workgroup
  confirm --token TOKEN|-`, the No-reminders WorkGroup page's read, Review
  and Apply (Administrators only; the read in any session, the others in
  a full-scope one); `workgroup confirm` records
  `admin_cmd_workgroup_confirm`. `workgroup show` also prints `excluding`
  and `excluding_from`, the set Reminders skip now (#1313).
- `pk-admin/1` (#1161): additive. `export comparison` no longer needs
  `--timezone`; without it the file uses the parish's time zone.
- `pk-admin/1` (#1211): additive. `delivery bounce-report MESSAGE_ID
  --address ADDRESS --note TEXT|- [--request-key KEY] [--yes]`, the Mail
  message page's Report a bounced address (full scope, Administrators only,
  prompts; `recipient_bounce_reported` and
  `admin_cmd_delivery_bounce_report`), and `kind` (`provider` or
  `reported_bounce`) in `delivery refusals` rows and `delivery
  refusal-show`.
- `pk-admin/1` (#1190): a change of default, kept on version 1. Without
  `--format`, `logs export`, `export census` and `test families-preview
  --names` now write XLSX (they wrote CSV), as every page's format menu now
  preselects XLSX. The document's fields are unchanged; a script that
  needs CSV passes `--format csv`.
- `pk-admin/1` (#1216): a deliberate change, kept on version 1. The files
  `export census` writes have a `ParishSoft status` column right after
  `Family`, and its JSON Lines a `parishsoft_status` key after `family`:
  "Not in ParishSoft" for a Family the current data no longer has, blank
  otherwise. Such a Family's `Family` (and `family`) is now blank; it read
  "Not in ParishSoft". The command's options and document are unchanged,
  and the only readers are Administrator-run assistants; a script that
  reads these files by position must change.
- `pk-admin/1` (#1267): a deliberate removal, kept on version 1, as for
  #1126. The local Ministry activity is gone: `ministries list` rows have
  no `active`, `report ministry` takes no `--activity` and its `filters`
  have no `activity`, and an `--filter activity=...` on `export ministry`
  is refused (`invalid`). The only readers are Administrator-run
  assistants.
- `pk-admin/1` (#1216, migration 0094): a deliberate change, kept on
  version 1, as for `export census` above. The files `export financial`,
  `export information` and `export limitations` write have a `ParishSoft
  status` column right after `Family` (both of `export limitations`'
  tables): "Not in ParishSoft" for a Family the current data no longer
  has, "No longer in this campaign" for one that has left the campaign
  (`export financial` and `export information`), blank otherwise. Such a
  missing Family's `Family` cell is now blank; it read "Unavailable
  Family" (financial, limitations) or "Family" (information). A Family or
  Member with no usable name in these files and in `export ministry` and
  `export ministry-packet` (removed since, #2394) reads "Name not recorded in ParishSoft" (it
  read "Family" or "Unavailable Member"). The commands' options and
  documents are unchanged, and the only readers are Administrator-run
  assistants; a script that reads these files by position must change.
- `pk-admin/1` (#463): additive. `export limitations [--show
  any|cannot_serve|cannot_attend] [--format csv|xlsx|pdf] [--timezone
  ZONE]`, the Limitations report's download (full scope, Administrators and
  Staff, the page's `talents_report_exported`), streamed as `export census`
  is.
- `pk-admin/1` (#463): additive. `integration list`, `integration show
  TARGET` and `integration status TARGET [--watch SECONDS]`, the
  Integrations pages' reads (any session, Administrators only, no event).
- `pk-admin/1` (#463): additive. `integration preview TARGET
  --expected-version VERSION (--changes JSON|- | --remove)` and
  `integration confirm TARGET --token TOKEN|- [--yes]`, an integration
  settings page's Save and Remove (full scope, Administrators only;
  `integration confirm` fresh-gated and prompting, recording
  `admin_cmd_integration_confirm`).
- `pk-admin/1` (#632): additive. `integration preview parishsoft
  --refresh-schedule DOCUMENT|-` changes the refresh schedule through the
  page's editor (with or without `--changes`, which is no longer required
  when it is given); the preview gains `schedule` (null unless the
  schedule changes) and `integration show` gains `refresh_schedule`
  (ParishSoft only, else null).
- `pk-admin/1` (#463): additive. `integration backup-probe [--folder
  LINK]` (the Off-site backups page's Test access, recording
  `admin_cmd_integration_backup_probe`) and `integration dismiss TARGET
  --request-id ID` (a key change line's Dismiss, recording the page's
  `credential_result_dismissed` and `admin_cmd_integration_dismiss`), full
  scope, Administrators only, neither fresh-gated nor prompting.
- `pk-admin/1` (#463): additive. `integration key status TARGET
  [--request-id ID] [--watch S]` (the Key replacement status page, any
  session, recording nothing), `integration key finish-switching-preview
  TARGET` (Finish switching's review, full scope) and `integration key
  finish-switching TARGET --token TOKEN|-` (its confirm button, full scope,
  fresh-gated and prompting, recording
  `admin_cmd_integration_key_finish_switching` and a `policy_change`
  notice).
- `pk-admin/1` (#463): additive. `integration backup-key challenge
  --public-key-stdin`, `integration backup-key preview --intent TOKEN
  --code-stdin` and `integration backup-key confirm --token TOKEN [--yes]`,
  the Backup encryption key page's steps (full scope; the confirmation is
  fresh-gated and prompting, recording
  `admin_cmd_integration_backup_key_confirm` and a `policy_change` notice).
  The public key and the code follow the preamble as one
  `pk-admin-public-key/1 <base64>` or `pk-admin-proof/1 <base64>` line,
  which the host wrapper's `--public-key-file PATH`, or `--code-file PATH`
  or `--code-stdin`, sends. The results have `version`, `current`,
  `fingerprint`, `challenge` and `intent`; `version`, `changes` and
  `preview`; and `created` and `request`.
- `pk-admin/1` (#463): additive. `integration key replace TARGET
  --expected-version V --secret-stdin [--changes JSON] [--yes]`, a settings
  page's Save with a new key (full scope, fresh-gated and prompting,
  recording `admin_cmd_integration_key_replace` and a `policy_change`
  notice). The key follows the preamble as one `pk-admin-secret/1 <base64>`
  line, which the host wrapper's `--secret-file PATH` or `--secret-stdin`
  sends; the result has `version`, `target`, `name`, `setup`, `changes`,
  `key_request_id` and `request`.
- `pk-admin/1` (#463): additive. `export roster [--show todo|all]
  [--ministry DUID] [--format csv|xlsx|pdf] [--timezone ZONE]`, the Roster
  changes to enter download (full scope, Administrators and Staff, the
  page's `roster_changes_exported`), streamed as `export limitations` is.
- `pk-admin/1` (#469): additive. `schedule preview`'s change document
  takes `series` entries ("this and following", the whole series, or
  delete a remembered series), and the preview gains `series_changes`.
- `pk-admin/1` (#528): additive. `census review PROPOSAL_ID --decision
  approved|ignored|unreviewed --expected-version VERSION [--note TEXT|-]
  [--request-key KEY]`, an Automatic Census changes row's Review (full
  scope, Administrators only, neither fresh-gated nor prompting;
  `census_change_updated` and `admin_cmd_census_review`). `export census
  --format jsonl` records gain `reviews`, the decisions `census review`
  takes on the row now.
- `pk-admin/1` (#463): additive. `campaign show`, `campaign preview
  --changes JSON|- --expected-version VERSION` and `campaign confirm
  --token TOKEN|-`, Campaign settings' read, Review and Apply
  (Administrators only; the read in any session, the others in a
  full-scope one); `campaign confirm` records `admin_cmd_campaign_confirm`
  and the page's own events.
- `pk-admin/1` (#1899): additive. `campaign create-preview --changes
  JSON|- --expected-version VERSION` and `campaign create --token
  TOKEN|-`, Create the campaign's Review and Apply for the deployment's
  first campaign (Administrators only, full scope, neither fresh-gated nor
  prompting); `campaign create` records `admin_cmd_campaign_create`.
- `pk-admin/1` (#632): additive. `integration schedule-preview
  [--refresh-schedule DOCUMENT|-]`, the ParishSoft page's live refresh
  schedule check (any session, Administrators only, no event).
- `pk-admin/1` (#1288): a change of meaning, kept on version 1.
  `send controls` `health` gains `required` (whether a sender check is
  needed) and `trouble` (why: `test_in_progress`, `provider_failure`,
  `test_failed` or `sender_changed`; null when none is needed). `ready` now
  means "held mail may be released": while paused it is true with `proof`,
  `checked_at` and `expires_at` all null when no check is needed, and
  otherwise only while a passed check is current, which now lasts 30
  minutes (it was five). It used to mean that an accepted test after the
  pause existed. A reader that took `ready` as proof of a test must read
  `required` and `checked_at` instead. The command mirrors the Pause and
  resume mail page, and its only readers are Administrator-run assistants.
- `pk-admin/1` (#1437): a correction, kept on version 1. A campaign
  change with financial stewardship enabled and a required financial field
  left empty reports that field's problem with `code` `required` (it was
  `invalid`), as an empty field elsewhere does. The closed set of codes is
  unchanged, and the only readers are Administrator-run assistants.
- `pk-admin/1` (#463): additive. `send pause-preview --reason TEXT|-`,
  `send resume-preview --reason TEXT|-`, `send resolve-preview --decision
  release|cancel|clear [--type KIND …] --reason TEXT|-` (full scope, no
  event) and `send confirm --token TOKEN|-` (full scope, fresh-gated and
  prompting, recording `admin_cmd_send_confirm`), Pause and resume mail's
  previews and confirmation.
- `pk-admin/1` (#463 PR 11a): additive. `followup list`, `followup show`,
  `followup update` and `followup bulk`, the Ministry follow-up queue.
- `pk-admin/1` (#1434): additive. `census edit PROPOSAL_ID
  --expected-version VERSION (--value TEXT|- | --clear) [--note TEXT|-]
  [--request-key KEY]`, an Automatic Census changes row's Edit value and
  Clear edit, and `census resolve-conflict PROPOSAL_ID --expected-version
  VERSION [--note TEXT|-] [--request-key KEY]`, its Use the Family's value
  anyway (full scope, Administrators only, neither fresh-gated nor
  prompting; `census_change_updated` and `admin_cmd_census_edit` or
  `admin_cmd_census_resolve_conflict`). `export census --format jsonl`
  records gain `editable` and `resolvable`.
- `pk-admin/1` (#463 PR 10): additive. `campaign shares-preview --changes
  JSON|- --expected-version VERSION [--campaign ID]` and `campaign
  shares-confirm --token TOKEN|- [--campaign ID]`, Share options' Review
  and Apply (full scope, Administrators only; the confirm records
  `admin_cmd_campaign_shares_confirm`).
- `pk-admin/1` (#463): additive. `content preview --delete ID [--delete
  ID ...] --expected-version VERSION` and `content confirm --token
  TOKEN|-`, the Pages and emails email tables' Delete (full scope,
  Administrators only, neither fresh-gated nor prompting; `content
  confirm` records `admin_cmd_content_confirm`), and `content preview
  --html HTML|-`, the content editors' live plain-text preview (no event).
- `pk-admin/1` (#1398): a removal, kept on version 1. Exports are
  point-in-time, so `export regenerate` is gone (an unknown command, exit
  2 `usage`), and `admin_cmd_export_regenerate` is no longer recorded;
  earlier events keep it. Make a new export with `export create` or the
  report's own export command instead.
- `pk-admin/1` (#1398, the window): a change of meaning, kept on version 1.
  `export status` `expires_at` is now the end of the export's download
  window (60 minutes after the file is published by default, the
  deployment's `export_download_window_minutes`), never later than the
  file's recorded end, and for a `failed` export (it used to be null) the
  end of its Retry window: one window after its latest failed run. Once
  that has passed, `export retry` and `export exact retry` with a new
  request key are exit 1 (`not_available`, where they used to run);
  repeating a recorded key still returns its result. Retrying a cancelled
  export, or a published one, is still `stale_version`.
- `pk-admin/1` (#558, migration 0110): a change of meaning, kept on
  version 1. The financial export's response dates (`first_start=`,
  `first_end=`, `latest_start=`, `latest_end=`) are now days in the time
  zone `--filter zone=…` names, as on the page; a date without it is exit 1
  (`invalid`). Its only readers are Administrator-run assistants.
- `pk-admin/1` (#463 PR 11b): additive. `followup roster-entered` and
  `followup roster-bulk`, the Entered in ParishSoft tick and Roster changes
  to enter's bulk mark, and `followup information-show` and `followup
  information-update`, an Additional information request's page and Save.
- `pk-admin/1` (#463 PR 11c): additive. `followup export [--ministry DUID]
  [--action A] [--state S] [--outcome O] [--sort S] [--format
  csv|xlsx|pdf] [--timezone ZONE]`, the Ministry follow-up queue's Export
  these requests (full scope, the page's `ministry_followup_exported`),
  streamed as `export roster` is.
- `pk-admin/1` (#1404 PR 6b): a deliberate change, kept on version 1.
  `content list` and `content show` print the text state `edited` where
  they printed `custom`, the word Pages and emails now shows (Edited; it
  was Customized). `empty` and `default` are unchanged. The only readers
  are Administrator-run assistants.
- `pk-admin/1` (#1547, 2026-10-17): a change of meaning, kept on version 1.
  No Admin action checks a sign-in's age any more, so the reason
  `fresh_authentication_required` is gone: a read-only or no-longer-live
  automation session at a fresh-gated (privileged) command is now exit 1
  with reason `denied` in its durable log entry, where it used to report
  `fresh_authentication_required`. The catalog's `fresh_gated` flag, the
  `automation_fresh_gate` event and the `fresh_gated` and `irreversible`
  notices keep their names and now mark a privileged command an automation
  session ran.
- `pk-admin/1` (ADM-13 PR 4a, #530): additive. `system mail-clear-preview
  [--no-wait]` (asks for a mailbox check, records no event) and `system
  mail-clear --token TOKEN` (always prompts; its event), Clear the halt
  ahead of System health's button. Neither needs a recent sign-in (#1547).
- `pk-admin/1` (ADM-13 PR 4b, #530): additive. `system mail-clear` also
  acknowledges the halt's critical-problems banner entries the preview saw,
  as System health's Clear the halt does.
- `pk-admin/1` (#1562, migration 0116): a change of meaning, kept on
  version 1. `delivery list` follows Sent mail: `--search` is replaced by
  `--recipient`, which also takes an email address; `--purpose`, `--mode`,
  `--from`, `--to` and `--zone` are new, `--state` gains `needs_attention`,
  `not_delivered` and `still_sending`, and the list now includes
  operational and security notices. The document adds `purpose`, `mode`,
  `start` and `end`; each row keeps its `mode` and `attempt`. Its only
  readers are the Administrator and the operator, who keep no legacy forms.
- `pk-admin/1` (#1562): a change of meaning, kept on version 1.
  `send progress` is replaced by `mail queue`, with no alias. Its document
  keeps `campaign_id`, `mode`, `paused`, `upcoming` and `send` unchanged
  and adds `counts`, `other_mode_queued` and `kinds`; a watch also runs on
  while any email is queued. Its only readers are the Administrator and
  the operator, who keep no legacy forms.
- `pk-admin/1` (#1622): additive. `users email-leaders --preview` and
  `--confirm`, the Users page's Email Ministry leaders review and Apply
  (full scope, the page's audit events and `admin_cmd_users_email_leaders`;
  `--confirm` prompts, `--yes` answers it).
- `pk-admin/1` (#1658, migration 0121): additive. A
  `schedule preview` change document may give a saved daily or weekly
  digest a `skip` date, which skips that one send; `schedule show` and each
  side of `schedule preview` list a digest's `skip_dates` (empty when none).
- `pk-admin/1` (#1735): additive. `information list`, `information
  decide` and `limitations decide`, the Additional information and
  Limitations worklists' decisions; `report limitations` gains `--stage`
  and the `stage` and `stages` fields; `report information` gains
  `--stage` and the `stage` and `stages` fields (null without it);
  `export limitations` gains `--stage`, `--format jsonl` and the
  document's `stage`; `export information` gains `--stage`.
- `pk-admin/1` (#1865): additive. `branding preview - [--size SIZE]
  --expected-version VERSION` and `branding confirm --bundle ID --token
  TOKEN|-`, the Parish logos page's upload with its review and its Apply
  (full scope, Administrators only); they record
  `admin_cmd_branding_preview` and `admin_cmd_branding_confirm`.
- `pk-admin/1` (ADM-11 PR 12, #1809): additive. The Go live page's
  actions: `go-live preview`, `go-live start`, `go-live status`, `go-live
  retry`, `go-live refresh-again`, `go-live stop`, `go-live
  confirm-preview`, `go-live confirm`, `go-live cancel-preview`, `go-live
  cancel` and `go-live families` (a streamed file).
- `pk-admin/1` (#1752): a deliberate change, kept on version 1, as for
  #1216. The files `export census` writes have a `Member's ParishSoft
  status` column right after `Who`, and its JSON Lines a
  `member_parishsoft_status` key after `who`: "Not in ParishSoft",
  "Inactive in ParishSoft" or "Deceased in ParishSoft" for a change whose
  Member is no longer an active, living Member of its Family, blank
  otherwise. The command's options and document are unchanged; a script
  that reads these files by position must change.
- `pk-admin/1` (#1755): additive. `census update-check [--request-key
  KEY]`, `census update-plan [PLAN_ID]`, `census update-confirm PLAN_ID
  [--request-key KEY]` (fresh-gated and prompting) and `census update-rerun
  PLAN_ID [--request-key KEY]` (prompting), the Update ParishSoft page's
  steps, recording `admin_cmd_census_update_check`,
  `admin_cmd_census_update_confirm` and `admin_cmd_census_update_rerun`. An
  error document of these commands may carry `reason`, the page's refusal
  code.
- `pk-admin/1` (#1755, decision 7): a rename, kept on version 1, with no
  alias. `census review --decision approved` is now `--decision accepted`
  (`approved` is a usage error, exit 2), and every `decision` the census
  commands print, and `export census --format jsonl`'s `reviews`, say
  `accepted` where they said `approved`. Its only readers are
  Administrator-run assistants.
- `pk-admin/1` (#1704): additive. `report pledges` and `export pledges`
  take the Pledges page's two new stages, `entered_incorrectly` and
  `confirmed`, and `report pledges` counts them in `stages`; the
  JSON Lines of `export pledges` gain `parishsoft_annual_pledge`, the
  files' new ParishSoft annual pledge column.
- `pk-admin/1` (#1747): additive. `report pledges` and `export pledges`
  take the Pledges page's `conflict` stage, and `report pledges` counts
  it in `stages`.
- `pk-admin/1` (#1562): additive. `delivery list` also lists the Ministry
  leader emails, as Sent mail does, and `--purpose` takes `leader_email`.
- `pk-admin/1` (#1873): additive. `content preview --edit {page,email}
  SLOT [--revision ID] --expected-version VERSION -` and `content confirm
  --edit {page,email} SLOT [--revision ID] --token TOKEN|-`, the content
  editor's Preview changes and its review's Apply (full scope,
  Administrators only; the fields as one JSON object on standard input;
  `content confirm` records `admin_cmd_content_confirm`). `content preview`
  prints `edit` (null for the Delete and the plain-text preview).
- `pk-admin/1` (#1786, delivery plan item 4): additive. `digest list`
  gains `reports`; `delivery list --purpose` and `send resolve-preview
  --type` take `admin_report`; `digest weekly-request` sends the Weekly
  report now. `schedule` changes can no longer add a `daily_digest` or
  `weekly_digest` (exit 1, `invalid`).
- `pk-admin/1` (#1786, delivery plan item 5): `report-email list`,
  `show`, `sends`, `copy`, `send-now`, `preview` and `confirm`, the Report
  emails page. Breaking: `digest list`, `digest daily`, `digest weekly`
  and `digest weekly-request` are removed with no aliases; their reads
  are `report-email list`, `sends` and `copy`, and the manual Weekly
  report is `report-email send-now`.
- `pk-admin/1` (#1786, delivery plan item 6): `report-email preview` takes
  `create`, `edit` and `unskip` entries. Breaking: a `skip` entry names its
  sends as `"sends": [SLOT, ...]` instead of one `"send": SLOT`.
- `pk-admin/1` (#2035, delivery plan item 7): `report-email render`, the
  row's Preview.
- `pk-admin/1` (#2036, delivery plan item 7): `report-email send-test`, the
  row's Send a test to me; `delivery list --purpose` takes
  `admin_report_test`.
- `pk-admin/1` (#1147): breaking. Quick updates (delta refreshes) are
  removed, so `status` `source` and `refresh status` no longer have
  `delta_succeeded_at`, `delta_failed_at` or `delta_refresh`, and
  `system health`'s `source` no longer has `delta_succeeded_at`. Every
  scheduled refresh is a full refresh; `data_as_of` is always the last
  full refresh's start (`full_started_at`). `integration set
  --refresh-schedule` refuses a rule of `kind` `quick`, and
  `integration show` no longer prints one.
- `pk-admin/1` (#2102): no output change. Help text uses the review
  pipeline's words: `census resolve --action entered` is Entered by hand
  and `reopened` Back to review, `census edit` writes rather than
  publishes, `report roster --show todo` is To enter by hand, and the
  `followup roster-entered` and `roster-bulk` help and prompt say
  Entered by hand instead of Entered in ParishSoft. The census edit
  refusal for a blank value says "Enter the value to use".
- `pk-admin/1` (#2102): a correction, kept on version 1. `mail queue`
  `kinds` no longer has `daily_digest` and `weekly_digest` rows, as the
  Mail queue page never should have: report emails replaced the digests
  (#1786), so nothing queues them and their rows were always zero. Sent
  mail and `delivery list --purpose` still list their past emails.
- `pk-admin/1` (#2102): no output change. The schedule pages' form lost
  its hidden day-of-week field; `schedule preview` still accepts a null
  `weekday` and refuses any other value as before (`invalid`, with
  `error.fields` naming `schedules.<id>.weekday`), with a new message.
- `pk-admin/1` (#2293): breaking. The financial period is now the
  commitment period and must start after the campaign ends, so the overlap
  confirmation is retired: `campaign show` `settings` no longer has
  `overlap_confirmed`, and the `campaign preview` and `campaign confirm`
  review no longer lists it. `campaign preview`, `campaign create-preview`
  and `schedule preview` (`window.overlap_confirmed`) still accept it as
  true, false or null and ignore it. A commitment period start on or
  before the campaign end date, or a changed campaign end date on or after
  the commitment period start, is `invalid` at the field.
- `pk-admin/1` (#2394): a removal, kept on version 1. The Follow-up packet
  was removed from the Admin portal, so `export ministry-packet` is gone
  (an unknown command, exit 2 `usage`), and
  `admin_cmd_export_ministry_packet` is no longer recorded; earlier events
  keep it. Use `followup export` (Ministry requests' Export these requests)
  or `export ministry` (one Ministry's join or leave list) instead.
- `pk-admin/1` (#2523): additive. `ministries leaders [--by-ministry]`, the
  Ministries page's Leaders and Leaders by Ministry tabs (any session,
  Administrators only; records `ministry_leaders_listed`, as the tabs do).
- `pk-admin/1` (#205): a change with removals, kept on version 1. Go-live
  prepares no Family links. `go-live status` loses `preparation`,
  `max_preparations` and `prepared_id`, and `go-live confirm-preview` loses
  `preparation_id` and `reprepared`; both gain `generation_id` (the
  campaign's active link generation). `go-live retry` no longer answers
  `links` or `links_discard`, only `cleanup`, `stop` or `mail_preparation`.
- `pk-admin/1` (#205): additive. `system health` gains `links_missing`: the
  current Testing draft has no Family links, so its email waits.
  `test families-preview`'s `credentials_ready` now means that the Testing
  rehearsal has started and the Family links are made, because Testing uses
  each Family's real code and link. `go-live start`'s prompt says that
  Testing sign-ins end and that Family codes and links keep working.
- `pk-admin/1` (#2780): a removal, kept on version 1. The `go-live`
  commands (`readiness`, `progress`, `preview`, `start`, `status`,
  `retry`, `refresh-again`, `stop`, `confirm-preview`, `confirm`,
  `cancel-preview`, `cancel` and `families`) are gone (an unknown command,
  exit 2 `usage`), and `admin_cmd_go_live_*` events are no longer
  recorded; earlier events keep them. Stop go-live's Apply, which the page
  asks about first, now needs `--yes` (`destructive`). Use `get` and `post` on the Go live
  pages and Production activation instead ([Going live](#going-live)).
- `pk-admin/1` (#2780): a removal, kept on version 1. `task list`, `task
  show`, `task retry`, `mail queue`, `send history`, `send controls`,
  `send pause-preview`, `resume-preview`, `resolve-preview`, `confirm`,
  `stop-preview`, `stop-confirm`, `rest-preview` and `rest-confirm`,
  `system mail-clear-preview` and `mail-clear`, the eight `delivery`
  commands, and `report-email list`, `show`, `sends`, `copy` and `render`
  are gone (an unknown command, exit 2 `usage`), and their `admin_cmd_*`
  events are no longer recorded; earlier events keep them. Use `get` and
  `post` on their pages instead ([Background work and the mail
  queue](#background-work-and-the-mail-queue), [Pause and resume
  mail](#pause-and-resume-mail), [Stop this send](#stop-this-send), [Send
  to the rest](#send-to-the-rest), [Clearing a halted mail
  sender](#clearing-a-halted-mail-sender), [Task retries](#task-retries),
  [Sent mail](#sent-mail), [Report emails](#report-emails)).
- `pk-admin/1` (#2780, #2779 slice 2g): a removal, kept on version 1.
  `report-email send-test`, `send-now`, `preview` and `confirm` are gone
  (an unknown command, exit 2 `usage`), and `admin_cmd_report_email_*`
  events are no longer recorded; earlier events keep them. The Report
  emails list's row actions are now submitters of its forms (`--submit
  report=REPORT`), Send now has a form per report that needs `--yes`, and
  New and Edit report email draw their recipients, blocks and time zone
  on the server (New from `start=daily` or `start=weekly`), so `post`
  submits them as drawn ([Report emails](#report-emails)).
- `pk-admin/1` (#2780): a removal, kept on version 1. `schedule show`,
  `schedule preview`, `schedule confirm`, `config request show`, `config
  request cancel`, `portal maintenance show` and `set`, `campaign show`,
  `preview`, `confirm`, `create-preview`, `create`, `shares`,
  `shares-preview` and `shares-confirm` are gone (an unknown command, exit
  2 `usage`), and their `admin_cmd_*` events are no longer recorded;
  earlier events keep them. Family portal availability's Close and Reopen
  now need `--yes` (`privileged`), and the schedule forms draw their
  `zone` with the campaign's time zone, so `post` submits them as drawn.
  `export status` and `export exact status` watch timeouts name their
  record. Use `get` and `post` on the pages instead ([Schedule
  changes](#schedule-changes), [Family portal
  maintenance](#family-portal-maintenance), [Campaign
  settings](#campaign-settings), [Create the
  campaign](#create-the-campaign), [Share option
  settings](#share-option-settings)).
- `pk-admin/1` (#2780): a removal, kept on version 1. `content list`,
  `show`, `history`, `preview` and `confirm`, `workgroup show`, `preview`
  and `confirm`, and `artwork show`, `remove-preview` and `remove` are gone
  (an unknown command, exit 2 `usage`), and `admin_cmd_content_confirm`,
  `admin_cmd_workgroup_confirm` and `admin_cmd_artwork_remove` are no
  longer recorded; earlier events keep them. Use `get` and `post` on the
  pages instead ([Pages and emails](#pages-and-emails), [Campaign
  images](#campaign-images), [No-reminders
  WorkGroup](#no-reminders-workgroup)).
- `pk-admin/1` (#2780): a removal, kept on version 1. `logs list`, `logs
  export`, `export comparison`, `status`, `cancel`, `retry`, `download`,
  `archive`, `financial`, `directory`, `postal`, `family-timeline`,
  `roster` and `limitations`, `export exact status`, `cancel` and `retry`,
  `report list`, `comparison`, `financial`, `limitations`, `roster`,
  `source-form` and `data-to-fix`, and `history preview`, `confirm` and
  `remove` are gone (an unknown command, exit 2 `usage`), as is the
  wrapper's `export fetch`, and their `admin_cmd_*` events are no longer
  recorded; earlier events keep them. The financial, Family directory,
  Timeline and campaign archive export forms now need `--yes`
  (`privileged`) and record the fresh-gate event, the export page's forms
  have stable ids (`export-download`, `export-retry`, `export-cancel`),
  and each Past campaigns row has its own Remove form, so `post` submits
  them as drawn. Use `get` and
  `post` on the pages instead ([System logs](#system-logs),
  [Reports](#reports), [Report exports](#report-exports), [Saving an
  export's file](#saving-an-exports-file), [Past
  campaigns](#past-campaigns)).
- `pk-admin/1` (#2780): a removal, kept on version 1. `census resolve`,
  `review`, `edit`, `resolve-conflict`, `update-check`, `update-plan`,
  `update-confirm` and `update-rerun`, `report pledges`, `export pledges`,
  `pledges decide`, `information list` and `decide`, `limitations decide`,
  and `followup list`, `show`, `update`, `bulk`, `roster-entered`,
  `roster-bulk`, `information-show`, `information-update` and `export` are
  gone (an unknown command, exit 2 `usage`), and their `admin_cmd_*` events
  are no longer recorded; earlier events keep them. No command prompts any
  more, so the wrapper forwards no terminal answer. Each review worklist
  row's decisions are a form of its own, `PREFIX-decide-ID`, Edit's,
  Entered by hand's, Add's and the bulk bar's forms hold their decision
  fields as drawn, and a decision that stands reads as `saved`; a Ministry
  request's page has stable form ids (`followup-form`,
  `followup-roster-mark`, `followup-roster-clear`), Save follow-up's
  submitter is `then=save`, and its contact zone is drawn with the
  campaign's. Use `get` and `post` on the pages instead
  ([Review worklists](#review-worklists), [Updating
  ParishSoft](#updating-parishsoft), [Ministry
  follow-up](#ministry-follow-up)).
- `pk-admin/1` (#2780): a removal, kept on version 1. By the
  Administrator's decision of 2026-12-07, every command that offered what
  no page does is gone with no replacement page: `export create` (and its
  PNG chart), `export information`, `export ministry`, `export exact
  create`, `export census`, `report participation`, `responses`,
  `information`, `ministry` and `census`, and `history list` (an unknown
  command, exit 2 `usage`); their `admin_cmd_*` events are no longer
  recorded, and earlier events keep them. The session commands, `sessions`
  and `commands` remain. Use `get` and `post` on the pages instead
  ([Reports](#reports), [Report exports](#report-exports), [Census changes
  download](#census-changes-download), [Past campaigns](#past-campaigns)).
- `pk-admin/1` (#2780): a removal, kept on version 1. `sessions` and
  `commands` are gone (an unknown command, exit 2 `usage`): read
  Automation access with `get automation_access`, and find pages with
  `pages`. Only the session commands print this schema now; their error
  document has `code` and `message` only (no `fields`, `reason` or
  `request_id`). The code `partial` is gone, and `confirmation_required`,
  `watch_timeout` and `watch_interrupted` belong to the generic verbs'
  documents alone.
- `pk-admin/1` (#3256): a refusal removed, kept on version 1. The commitment
  period may start before, during or after the campaign, so a `post` whose
  period overlaps the campaign dates is no longer `invalid`. This ends the
  rule in the #2293 entry above.
- `pk-admin/1` (#4386): a deliberate change, kept on version 1. The files of
  Additional information and Limitations have `Phones` and `Emails` columns
  right after `Family DUID`, and the Ministry requests file has `Submitted`
  right after `Request`; a script that reads these files by position must
  change.
