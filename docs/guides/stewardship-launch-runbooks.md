# Stewardship launch runbooks

The operator's procedures for the situations the
[v1 launch scope](../plans/stewardship/v1-launch.md#launch-critical-remaining-work)
(item 6, the launch portion of
[OPS-08.05](../tasks/stewardship/operations.md#ops-08-observability-health-and-operational-runbooks))
expects during the first live campaign: Production activation, Stop
go-live and Cancel go-live, a mail-provider outage, a ParishSoft outage, pausing and resuming
delivery, and messages whose delivery is unknown. It also covers watching the
HTTPS certificate and withdrawing published campaign artwork.
Deployment, upgrade and rollback are the
[deployment runbook](stewardship-deployment-runbook.md), whose
[scripted upgrade](stewardship-deployment-runbook.md#scripted-upgrade) and
[scripted rollback](stewardship-deployment-runbook.md#scripted-rollback)
are the normal way to move a live deployment between release digests;
backup and restore are
the [backup runbook](stewardship-backup-runbook.md); checking a credential
against its provider is the [smoke tools guide](stewardship-smoke-tools.md).
Each procedure below says what you will see, what the system does by itself,
what you do, how you know it is over, and what not to do. Where a procedure
and a linked guide disagree, the guide is right.

## How you learn something is wrong

The application records operational incidents and notifies every current
Administrator by email, and by Slack when the optional channel is configured,
when an incident opens, escalates or resolves, and repeats its notice while
it stays open, less often the longer it lasts (down to once a day). Some, such
as **Background task failed**,
[end without a message](../specs/stewardship/background-processing/spec.md#how-an-incident-ends)
after six hours without a new failure, so look for the cause even when nothing
more arrives. Warnings
escalate to critical, and the first repeat goes out, after the windows set in
the deployment YAML's `operational_alerts` (900 seconds each by default, 30
minutes for source staleness; set before provisioning, and
[not changed later](../development/stewardship-deployment.md#changing-the-yaml-of-an-installed-site)), as the
[operational alerts guide](stewardship-operational-alerts.md#operational-policy-configuration)
describes. Notices name the deployment mode and the incident kind only, never
a Family, a credential or a message.

Operational email goes out through the same Google Workspace mailbox as
campaign mail, so during a mail-provider outage its own alert may never
arrive. Configure the optional Slack channel for that reason. In the portal,
every Admin page shows **Critical problems in the past 24 hours** when
there are any, the home page lists open security events and recent failed
background tasks, and the Background work page carries the Admin-only warning
that links to unresolved `delivery_unknown` messages. Notices are sent only
about an incident, so a quiet day is normal and
proves nothing; for a heartbeat, watch for the daily Admin report arriving on
schedule.

Nothing inside the application watches its own HTTPS certificate: if renewal
fails, the first sign is browsers refusing the site. Nor can the application
tell you that its own scheduler, worker or database has stopped, since they
make the alerts. Set up the [outside monitor](#outside-monitor), and have it
watch the [certificate](#certificate-expiry) too.

## Production activation

Activation is an Administrator's portal workflow, the four-step **Go live**
page, with one operator step at each end. The Administrator acts twice, each
time in a dialog: **Start go-live** and **Confirm Production**. The system
does everything in between by itself. Going live is irreversible in part:
Start go-live deletes the rehearsal (Testing) data for good, even if going
live is later stopped or cancelled. Plan it for a quiet hour, with the
Administrator and the operator both available. Every step updates itself;
you can leave a step and come back, and a reload returns to the same step.
The page's design is the admin-portal specification's
[Go live page](../specs/stewardship/admin-portal/spec.md#go-live-page). The
[go-live readiness](stewardship-go-live-readiness.md),
[link preparation](stewardship-production-activation.md),
[Production confirmation](stewardship-production-confirmation.md) and
[withdrawal](stewardship-production-withdrawal.md) guides are the historical
implementation records of the server side it reuses.

**Timing.** No click has to be timed against the ParishSoft refresh
schedule. Check and Start go-live need a completed **full** ParishSoft
refresh for the current organization and campaign, but not a recent one
([#1812](https://github.com/epiphany40223/parishkit/issues/1812)): Start
go-live queues the go-live's own full ParishSoft refresh, and every later
step uses that one. From then on the scheduled refreshes
[wait for the go-live](../specs/stewardship/background-processing/spec.md#refreshes-wait-for-go-live):
they hold until 60 minutes after that refresh has finished and the Testing
cleanup has completed, and never longer than 3 hours after Start (or after
**Refresh and check again**, which starts a new hold). Confirm
Production within that hold. If it ends first, Confirm Production says "ParishSoft
refreshes resumed while this waited" and offers **Refresh and check
again**. A refresh during a go-live is harmless to the Family links: each
refresh only adds a link for a Family that has none.

1. **Operator: back up and check debug logging.** Have an Administrator
   choose **Take a backup now** on System health, or run the backup by hand,
   and confirm its off-host copy, as the
   [backup runbook](stewardship-backup-runbook.md) says. Then confirm that debug logging is off in every running container,
   since debug logs can hold Families' personal data and the validation
   deployment tool turns it on by default
   ([deployment runbook](stewardship-deployment-runbook.md#pre-launch-fast-deploys)).
   An Administrator sees it first on System health: its Debug logging panel
   lists every service that has it on, and **Turn off debug logging** turns
   it off in all of them within about a minute, without a restart
   ([deployment runbook](stewardship-deployment-runbook.md#turn-off-debug-logging-530)).
   The Go live page's Check step also warns when the last backup completed
   and while debug logging is on. That leaves the setting on the server, so
   still remove it here. Check again whenever a container is recreated
   later:

   ```sh
   for id in $(docker compose ... ps --quiet); do
     printf '%s ' "$(docker inspect --format '{{.Name}}' "$id")"
     docker inspect --format '{{join .Config.Env "\n"}}' "$id" |
       grep '^PARISHKIT_DEBUG_LOGGING=' || echo '(not set)'
   done
   ```

   Every application service and the proxy must show
   `PARISHKIT_DEBUG_LOGGING=0`; the database and Valkey show `(not set)`. For any `=1`, recreate that
   service from a shell where the variable is unset or `0`
   (`PARISHKIT_DEBUG_LOGGING=0 docker compose ... up --detach --force-recreate
   SERVICE`) and check again before going on. After activation, every Admin page shows a "Debug
   logging is on in Production" notice if the web service still has it on.
   A service started with debug logging on also logs a WARNING
   `debug_logging_enabled` line right after `startup_validated`, so
   `docker compose ... logs SERVICE | grep debug_logging_enabled` finds it.
2. **Administrator: Check.** In the menu's Campaign setup group, choose
   **Go live** (`/admin/campaign/go-live/`); the last step of Campaign setup
   opens it too. The step bar reads "Step 1 of 4: Check". The page lists the
   things to fix before going live, each with a link to the page that fixes
   it. Clear them beforehand: every provider credential must have a current
   check; a selected Family test email must have been previewed and sent
   successfully with the current configuration; no Testing delivery may be
   unfinished or unknown; and no configuration change may be pending. A
   full ParishSoft refresh must have completed since the campaign's dates
   and financial periods were last changed; if Check says one is needed, use
   **Refresh now** on the **Refresh from ParishSoft** page
   (`/admin/parish/parishsoft-refresh/`, while the campaign is set up the
   wizard's **Load ParishSoft data** step) and wait for it to finish. An older
   full refresh needs nothing: Start go-live refreshes again. One line says
   what going live now would do: make the campaign active at once (its
   initial mail is then prepared and sent) or schedule it for its start.
   The Family and Admin
   mail counts and the Testing cleanup counts are in a disclosure under it.
   Then choose **Check readiness and public web address**; its result shows
   in place. Checking changes nothing.
3. **Administrator: Start go-live.** Once Check says **Everything is
   ready.**, choose **Start go-live**. The dialog "Start going live?" says
   what happens next, shows the Testing data to be deleted (with a link to
   the Testing responses) and the caution that deleted Testing data cannot
   be restored, that Testing sign-ins end now and that Family codes and links
   keep working (one in a Testing email now opens that Family's real form).
   **Apply**
   is the acknowledgement; there is no separate tick box. Apply checks
   readiness and the public web address again and refuses inside the dialog
   if anything fails, naming why. An accepted Apply opens Prepare.
4. **Administrator: watch Prepare.** Three boxes, **Delete Testing data**,
   **Refresh ParishSoft data** and **Check Family links**, each read Not
   started, In progress, Done or Failed, with one detail line for the
   current box. While they run there is nothing to do. The Family links are
   made before go-live, by the ParishSoft refreshes of the Testing draft
   (or by the go-live's own refresh if the draft has none yet); go-live
   only checks that every Family has its link, and sends no email and
   changes no Family code or link. The step's one action, when there is
   one:
   - **Retry** when Delete Testing data is Failed after its automatic
     retries; it retries the same task and changes no data.
   - **Refresh and check again** when the go-live's refresh failed, when
     the Family links couldn't be made, or when the refresh hold ended; it
     starts a new refresh, which adds any missing link, and checks the
     links again, without deleting Testing data again.
   - **Continue to Confirm Production** once all three boxes are Done.
5. **Administrator: Confirm Production.** The step shows one impact
   preview with its as-of time: whether the campaign becomes active now or
   is scheduled (with its start time), the Families with and without an
   eligible email, and the Family and report emails due at once. Check it,
   then choose **Confirm Production**. In the dialog ("Go live now?" or
   "Schedule the campaign?") type `Production` and choose **Apply** (going
   live now with emails due at once, the button names them instead: **Go
   live and send N emails**, counting the Family and report emails). If
   anything shown changed in between (ParishSoft data, emails that fell due,
   the start time passing, the public web address check), Apply confirms
   nothing and says so inside the dialog: close it, review the updated
   preview and confirm again. No step expires for the time it has been
   open.
6. **Administrator: watch Production activation.** Apply (or Go live and
   send N emails) opens
   **Production activation** (`/admin/campaign/production/`, the step bar's
   Activation step). A campaign that became active shows three boxes:
   **Go live** (Done), **Prepare initial emails** and **Sending**. Initial
   mail is prepared in the background until the heading says **Campaign
   active. Initial campaign mail is prepared.**; Sending then links to Sent
   mail, where delivery is followed. If preparation fails after its
   automatic retries, its box is Failed and the page offers **Retry**, which
   repeats no work already done; nothing rolls Production back.
   Administrators then get an alert, "Preparing mail after going live
   failed", which ends by itself once the mail is prepared. Another, "Email
   of a send failed before it was sent", comes when a single email could not
   be prepared or handed to the mail service, and says where to act. If many
   failed, find the cause before anybody tries them again. A campaign
   confirmed before its start says **Campaign scheduled.**: no initial
   preparation runs, and the ordinary mail schedules send its mail from the
   start.
7. **Operator: back up again.** Take a backup once Production activation
   is settled, and again after each large send, so a restore loses as
   little as possible.

**Stop go-live** (on Prepare and Confirm Production, before Production is
confirmed) stops the Testing cleanup at its next safe point; every Family
code and link stays. Its dialog says what stops; Apply opens Check, which
says **Stopping go-live** until cleanup has stopped and then "Go-live
stopped at" its time. Testing data already deleted is not restored, and the
campaign stays a Testing draft. If stopping fails after its automatic
retries, Check offers **Retry stopping go-live**; Start go-live is
unavailable until stopping finishes.

**Cancel go-live** returns a *scheduled* campaign to a Testing draft, and is
possible only before its start: once the start passes, the campaign is active
and stays live. On Production activation, choose **Cancel go-live**. The
dialog "Cancel go-live?" shows the scheduled mail runs and unsent messages it
cancels and what stays in history, and the caution that Testing data deleted
earlier is not restored. Unsent emails to Ministry leaders are cancelled too,
soon afterwards, but are not in its counts. One waiting for a retry is
cancelled only when that is due, and is sent if the site is live again by
then. So once you have gone live, look at **Last emailed** on the Email
leaders tab of Users first, and email again only those whose email was not
sent. Enter the reason and choose **Apply**, which is the
acknowledgement (no tick box). Mail that is being sent, of uncertain
delivery or needing recovery blocks the cancellation: the dialog says so,
with links to Pause and resume mail and Sent mail; resolve that work and try
again before the start. A cancellation opens Check, which says "Go-live
cancelled at" its time.
Cancel go-live is not offered while delivery is paused: Production
activation then says why instead of showing the button. Resume first, which
needs the sender test described below, so do not pause a scheduled campaign
whose go-live you may cancel while the provider is down. After a
cancellation, going live again needs the whole cycle above, from Check,
including a new Testing cleanup. Cancel go-live keeps every Family code and
link, so going live again uses the same ones. The codes in letters already
posted therefore open the form in Testing meanwhile, and the new cleanup
deletes what those Families enter.

The [review ledger](stewardship-activation-runbook-reviews.md) records how
this procedure was checked against the code before the Go live page
replaced the separate readiness, cleanup, Family links, confirmation and
Cancel go-live pages
([#1585](https://github.com/epiphany40223/parishkit/issues/1585)).

## Measuring the launch send

The launch sends one invitation to each eligible Family, about 1,100
messages. Measure it with the read-only
[mail send report](stewardship-mail-send-report.md#running-it), so the
next large send (the reminders) can be planned from real numbers.

**Before it starts.** Note the time you confirm Production (or the start
date, for a scheduled campaign). Check that `docker compose ... top
mail-dispatch` lists two application processes: the mail worker and its
second mail consumer (`runtime ... --queue mail`; see
[two mail consumers](stewardship-family-mail-dispatch.md#two-mail-consumers)).
The daily limit counts every recipient sent in the last 24 hours, Testing
sends included, and holds back 200 of its 9,750 for receipts and digests.
The launch's recipients (each head-of-household address counts) must fit
the remaining 9,550, less whatever else was sent in the 24 hours before it.

**While it runs.** Watch **Mail and Family portal › Mail queue** in the
Admin portal
([Family send progress](../specs/stewardship/admin-portal/spec.md#family-send-progress)).
It updates by itself every few seconds with the sent, remaining, failed and
uncertain counts, the current rate and an estimated finish time, and it does
not slow the send down. It can be opened as soon as Production is
confirmed: it waits for the invitations to be scheduled and then follows
them to the end. For the operator's view, run the report with
`purpose='initial'`, `since` a few minutes before the confirmation and
`until` a time in the future. Its **Overview** shows how many invitations
have gone out so far and the rate. While the send runs, any daytime full
refresh waits
([why](../specs/stewardship/background-processing/spec.md#daytime-refreshes-wait-for-a-bulk-family-send)),
so a ParishSoft change can take up to about 2 hours to arrive; if a change
can't wait (say, a Family's address fix), **Refresh now** on the home page
after making it still runs, but it slows the send and the Family form. Every ParishSoft change arrives with the next full
refresh, scheduled at the ParishSoft integration's listed times (02:00
alone by default) or started with **Refresh now**; quick updates were
removed in [#1147](https://github.com/epiphany40223/parishkit/issues/1147).

Don't restart or upgrade anything until the send has finished: a
[restart](#restarting-the-host) can leave emails in `delivery_unknown`, and an
upgrade takes the Family form down for a while. Automatic updates wait while a
task runs or an email is being handed over
([HT-R-022](../specs/host-tooling/spec.md#maintenance-barrier)). They don't
wait for a send that is paused or held by a sending limit: its emails stay
queued, but the Family form goes down for the update. The Administrators' side of the day is the help topic During the campaign, "On the
opening day".

**Afterwards.** **Mail and Family portal › Family email history**
([Family email history](../specs/stewardship/admin-portal/spec.md#family-email-sends))
keeps the send's final counts, its first and last times and its duration,
and each count opens those emails on Sent mail. Once the Family send
progress panel is settled, run the report again with `until` after the
last outcome, and record in the operators' notes:

- **Overview:** the message count, `wall_clock` and `accepted_per_minute`.
  With two mail consumers the send is expected to take about 20 minutes, at
  roughly 50 to 60 accepted per minute. One consumer manages about half
  that.
- **Phase timings:** `request_ms` (preparation) and `data_ms` (Gmail's
  DATA) at p50 and p90. Before the guard-planning fix, `request_ms` was
  about 2.4 s at p50 on the validation host and most of each message's
  time. A large `wait_ms` only means messages queued behind each other.
- **Limits, retries and unknowns:** these should be empty. A limit
  refusal pauses sending and resumes it by itself. Messages left in
  `delivery_unknown` need the [procedure below](#messages-in-delivery_unknown).

Then take the backup that step 7 of the activation asks for.

## Mail-provider outage

**You see:** the `mail_provider_unavailable` incident opens, reaching you by
Slack if configured (its email may not arrive, for the reason above) and as
the critical-events banner; Family or staff mail stops arriving; the
**Sent mail** page (`/admin/mail/sent/`) shows messages in
`retry_wait`.

**Start at System health.** The alert says "Email sending failed", whatever the
cause, and links System health, whose Mail tile says what happened. If the mail
service refused the emails themselves, follow
[when the emails themselves are refused](#when-the-emails-themselves-are-refused)
instead of the steps below. That alert's email does usually arrive, since its
text is another one.

**The system does:** it opens the incident on a systemic failure or on three
consecutive unavailable results for the same provider configuration, and
resolves the incident by itself only after a real healthy SMTP observation
newer than the last failure (after a systemic failure that halted campaign
sending, only once the halt is over and a Family or report email is accepted),
as the [mail health guide](stewardship-mail-health.md) explains. If sending
halts again while the incident is open, the alert comes again once the gap
between repeats is over, 15 minutes at first. The same failure
also pauses campaign sending in the running `mail-dispatch` process:
invitations, reminders, receipts and reports stay queued (`pending` or
`retry_wait`). After three unavailable results the pause lasts 10 minutes,
then one message is sent as a probe; a healthy result resumes sending and
resolves the incident, and another failure pauses again at once. Unavailable
results do not use up a message's five provider attempts, so a long outage
fails no message (unless it lasts 7 days). A message whose sending process had
to be stopped before `DATA`, for example because the server could not look up
Google's address, counts as such a result too
([#4267](https://github.com/epiphany40223/parishkit/issues/4267)). So does a
secure connection that fails, for example because a router answers in Google's
place with its own certificate, or the server's clock is far off.
A systemic failure (a
configuration or credential fault that waiting cannot fix) instead stops
campaign sending until `mail-dispatch` restarts or the halt is cleared. A
message that met a
systemic failure before the `DATA` command was sent, or met a relay
refusal of `DATA`, becomes a failed delivery, as does one that used up
its five provider attempts on other temporary refusals; one whose
preparation retries ran out stays pending, or waiting to retry, with a
failed task; one the provider may have accepted without confirming, including
one that met a systemic failure after `DATA` was sent (an unexpected reply
to `DATA`, for example), becomes
`delivery_unknown` (below). None of these is retried automatically.

The mail service refusing the emails themselves, for three Families in a row,
halts sending too; its
[own steps](#when-the-emails-themselves-are-refused) are below.

**You do:**

1. First check the server's date and time: `timedatectl` on the server shows
   them and whether they are synchronized. With a wrong clock Google refuses a
   good key ([#4066](https://github.com/epiphany40223/parishkit/issues/4066)).
   Usually that only pauses sending, which goes on by itself once the clock is
   right, and the `mail-dispatch` log has `google_refused_for_clock`. If that log
   has `google_tls_failed` instead, the secure connection to Google failed. With
   the clock right, see on the server which certificate is presented:

   ```sh
   openssl s_client -connect smtp-relay.gmail.com:465 -servername smtp-relay.gmail.com </dev/null | openssl x509 -noout -issuer -dates
   openssl s_client -connect oauth2.googleapis.com:443 -servername oauth2.googleapis.com </dev/null | openssl x509 -noout -issuer -dates
   ```

   Google's own names Google Trust Services as the issuer.
   - Another issuer: a firewall or router answers in Google's place. Exempt both
     addresses from its inspection of secure traffic, or sign in to the
     network's own page if it shows one.
   - No certificate: something blocks the connection or answers without a secure
     one. Look at the firewall and the internet connection.
   - Google's, and its dates are right: the site's own list of authorities may be
     out of date. Update the site.

   Sending then goes on by itself; replace no key. Otherwise check
   the provider's own status and the Workspace admin console for the
   delegated mailbox (suspended account, revoked delegation, quota) and
   for the SMTP relay rule Stewardship sends through: turned on at the
   top-level organization, the server's current public IP address listed,
   the delegated mailbox a registered user, and no change made in the last
   24 hours that Google may not have applied yet. A relay refusal
   ("Mail relay denied") halts sending as a systemic failure and never
   marks an address refused; the
   [Google setup guide](stewardship-google-setup.md#if-the-relay-refuses-mail)
   lists the causes.
2. Run the mailbox smoke check inside `mail-dispatch`
   (`smoke --target google_workspace --delegated-email …`), with the exact
   delegated address the integration uses. `invalid` means Google refused the
   credential *or its delegation*, or the relay refused the sign-in: a
   revoked domain-wide delegation, a suspended mailbox, a mistyped address
   or a relay not set up for this server all read as invalid, and replacing
   the key fixes none of them. The check signs in only; a relay that
   refuses mail after sign-in shows only when mail is sent, so with
   `--send-to` the one smoke message tests that too. `unavailable` means an outage, a wrong server clock or a failure the
   check could not explain; treat it as the provider until shown otherwise.
   Replace no key for it. Sending goes on by itself, unless System health says
   that the mail sender is halted: then clear the halt once the check passes.
3. Only when the admin console shows the delegation, mailbox and relay are fine and
   the check still says `invalid`, replace the service-account key, as
   [Replacing a provider credential](#replacing-a-provider-credential) below
   describes.
4. If the outage is long during the live campaign and reminders would bunch
   up, pause delivery (below) and resume when the provider is back.
5. After a systemic failure, once the fault is fixed (the smoke check says
   `valid`), restart campaign sending. An Administrator can clear the halt
   without the server: settle every **Not sure it arrived** message first
   ([below](#messages-in-delivery_unknown)), then use System health's **Clear
   the halt** in the Mail tile, which asks the mail sender for its own
   mailbox check, and confirm once it passes. Or do the same with `pk-admin`:
   post the page's `clear_preview` form, then its `clear-halt-confirm-form`
   (the [automation guide](stewardship-admin-automation.md#clearing-a-halted-mail-sender)
   describes both). One
   probe email per consumer is then sent; if the fault is still there,
   sending halts again. If System health still shows a halted mail sender
   but the preview says nothing is halted (a halt the sender could not
   record, for example one from a marker an older release wrote), restart
   `mail-dispatch` as below. Only if **Clear the halt** can't be used, for
   example because the Admin portal does not open, `restart mail-dispatch` on
   the deployment's Compose file and project name. That lifts the halt unseen
   and tries an email again, without the mailbox check and without asking for
   the emails that are **Not sure it arrived**. After an
   outage of unavailable results no restart is needed:
   sending resumes by itself within about 10 minutes of the provider
   recovering.
6. If you paused in step 4, first settle every **Not sure it arrived** message
   (described below; confirming, recording it not sent and the held resend all
   work while paused), then resume once the page's other resume conditions
   hold (see [Pausing and resuming delivery](#pausing-and-resuming-delivery)).
   On the **Sent mail** page (`/admin/mail/sent/`), choose the **Failed
   (when it was sent)** state and look at the messages last changed during the outage. Open each
   one that should still go and answer **Send it again?** with **Yes** on its
   page (unavailable while delivery is paused), or, when many should go, tick
   them in the list (or use **Select all N matching**) and choose **Send again**, which retries each the same way
   after one review ([Sent mail bulk
   actions](../specs/stewardship/admin-portal/spec.md#sent-mail-bulk-actions)).
   Then choose the **Failed (before it was sent)** state, select the messages
   that should still go and choose **Try again now**. The plain **Failed**
   state lists both kinds, which need different actions. If you did not pause,
   settle any **Not sure it arrived** message as described below. The
   [operator diagnostics ledger](stewardship-operator-diagnostics-reviews.md)
   records the last check of this step.

**It is over when:** the incident has resolved, `mail-dispatch` has been
restarted or the halt cleared if the failure was systemic (the incident then
ends only after a Family or report email is accepted: if nothing is left to
send, use **Send a test to me** on a report email, which is refused while mail
is paused), and the **Still sending (queued)**
and **Still sending (waiting to retry)** lists on the deliveries page are no
longer growing and their messages move on as their due times pass. Do not resend by hand outside the
portal, and do not resolve a `delivery_unknown` message without evidence, but for the
[one exception](#messages-in-delivery_unknown) in step 2 there. The
[gate round 3 ledger](stewardship-gate-round3-fixes-reviews.md) records how
this procedure was checked against the code.

### When the emails themselves are refused

The mail service
[halted Family mail](../specs/stewardship/background-processing/spec.md#when-the-provider-keeps-refusing-the-emails)
by refusing the emails to three Families in a row. System health's Mail tile
says so with the code, under **Clear the halt**. The mail worker's log has it
too. With this cause, one line gives the number of Families and the code; with
any other fault, nothing is found:

```sh
docker compose ... logs mail-dispatch | grep mail_refused
```

The mailbox smoke check and a new key don't help, since signing in works.

1. Look the code up in Google's
   [Gmail SMTP errors and codes](https://support.google.com/a/answer/3726730).
   A code such as `550 5.7.1` can mean that the text is taken for spam, or a
   policy against the sender. `550 5.7.26`, `5.7.27` and `5.7.30` mean that
   the email didn't pass the sending domain's DMARC, SPF or DKIM: see
   [Set up SPF, DKIM and DMARC](stewardship-google-setup.md#set-up-spf-dkim-and-dmarc).
2. Change what is wrong **before** you clear the halt: the email's text on
   Pages and emails, or the sender's settings and domain records. Wait until
   **Change status** says Applied: Confirm of Clear the halt waits for it too,
   but a restart of the mail sender doesn't. Otherwise
   the emails to three to six more Families are refused before sending halts
   again. If fewer than three waiting emails were never tried, nothing halts
   again, so look at Sent mail and Mail queue afterwards.
3. Settle every **Not sure it arrived** message, then choose **Clear the
   halt** in the Mail tile
   ([step 5 above](#mail-provider-outage) describes both ways).
4. If you changed the text of an invitation or reminder, every Family that is
   still due it gets it with the new text by itself, the failed ones included.
   If you didn't, the waiting emails go by themselves, each at its next try,
   and the failed ones need **Send again** on Sent mail (step 6 above). Nobody
   gets the email twice, since a refused one was never accepted.

**It is over when** the incident has resolved: a "RESOLVED" notice comes only
after a Family or report email sent after the halt was accepted. The alert's
own email, leader emails and security notices don't count. If nothing is left
to send, use **Send a test to me** on a report email.

### A message waiting hours to retry

This is not an outage. If one Family's message
sits in `retry_wait` for hours while other mail is delivered, the receiving
mailbox is probably throttling it (every address refused with a temporary
code such as `450 4.2.1`), or its mail service refuses the email by a policy
(`550 5.7.1`), which sets no address aside. Such a message retries after
15 minutes, 1 hour, 4 hours and 12 hours, about 17 hours in all, and then fails visibly like any
exhausted retry ([Family mail dispatch](stewardship-family-mail-dispatch.md)).
Nothing needs doing for one Family; Sent mail does not yet show the mail
service's own words (#382). If most of a send waits so, Google is probably
refusing the text or the sender: [pause delivery](stewardship-delivery-pause.md)
and find out why before the tries run out. An email that failed this way can
be sent again from Sent mail, and then gets all its tries again, so it takes
another 17 hours or so to fail. Fix the cause first. Until a Family's failed
invitation is sent again, the Family gets no reminder.

## Backup encryption key changed

**You see:** the `backup_key_changed` incident (CRITICAL), and in System
logs a `configuration_digest_mismatch` entry whose description says a backup
was sealed to a different encryption key than the backup before it.

**The system does:** it keeps backing up and copying off-site with the new
public key. Nothing checks that the kept private key opens those backups,
so a replaced key file, or a public key that is not the kept private key's
pair, leaves every backup green but impossible to restore. The incident
stays open for two days after the change and then resolves by itself; that
does not mean anyone confirmed the key. The change is announced once: its
alert is not repeated while the incident stays open, and its end sends no
"resolved" alert.

A key an Administrator replaced on the **Backup encryption key** page
also sends a "Backup encryption key replaced" security alert, and this
incident opens as a WARNING that escalates about 15 minutes later; one
that was CRITICAL from the start means the key changed some other way.

**You do:** ask the server operator who holds the private key. Unless they
installed a new key on purpose, they find out why the key file changed.
Either way they open the newest backup with each kept copy of the private
key, as the backup runbook's
[restore drill](stewardship-backup-runbook.md#restore-drill) does with
`backup-open`, and record which copies opened it. Then an Administrator
selects **I opened the newest backup with the kept private key** on the
**Backup encryption key** page, which ends the incident at the next check.

## ParishSoft outage

**You see:** the `source_refresh_failed` incident (a refresh failed) or
`source_stale` (a scheduled full refresh is more than `source_stale_seconds`,
30 minutes by default, late); the home page's "ParishSoft data as of" time
stops advancing, and its connection line may read "failing since".

**The system does:** it keeps serving the last successful snapshot, so the
Family form, reports and staff pages keep working on that data; it tries again
at the next scheduled refresh (**Refresh now** on **Refresh from ParishSoft** tries
at once) and resolves the incident by itself
after a successful refresh of the current scope, as the
[source health guide](stewardship-source-health.md) explains. While a refresh
failure keeps notifying, overdue-data (`source_stale`) reminders pause, so one
outage sends one stream of notices; once the failure stops notifying, they
resume. Two other source incidents are refusals, not outages:
`source_tenant_mismatch` (the key no longer reaches the organization chosen in setup, which System health names
"Name (ID)"; a key that also reaches other organizations is fine, and only
the chosen one's data is loaded) and
`source_destructive_change` (a load lost an
unexpected share of records or of eligible Families). The application holds
those refreshes and does not overwrite the snapshot; stop and investigate
before touching the credential or the source. For a destructive change, see
[Accepting a large ParishSoft change](#accepting-a-large-parishsoft-change).
A third, `source_retention_failing` (WARNING, escalating to CRITICAL if it
persists), is housekeeping. It opens in either of two cases:

- **Skipped:** the last three refreshes each skipped removing old
  ParishSoft copies. The System log shows a `source_retention_skipped`
  entry per refresh, and the worker's log names its failure category.
- **Stalled** ([#833](https://github.com/epiphany40223/parishkit/issues/833)):
  the last 12 refreshes each stopped their cleanup at its time or lock
  limit, removed nothing, and old work is still waiting (a compacted copy
  not reclaimed, or a superseded report generation not removed, more than
  two days on). The System log shows `work_budget_reached` (INFO, a lock or
  time limit) or `task_timed_out` (WARNING, a statement limit) entries for
  those refreshes, not `source_retention_skipped`. The usual cause is lock
  contention, such as a Campaign row held by a long transition on every
  refresh, or a backlog too large to finish in the budget.

Refreshes still work, but the database keeps growing until the cause is
fixed. It resolves after a refresh gets through the cleanup without a skip
and the stall's conditions no longer hold.

**You do:**

1. Check ParishSoft's status and whether the API key still works: run the
   read-only smoke check inside `worker`
   (`smoke --target parishsoft --organization-id …`).
2. If the key is invalid, do not replace it blindly: confirm with the parish
   that the key reaches the organization the ParishSoft settings page names
   ("ParishSoft organization: Name (ID)"), then replace it as
   [Replacing a provider credential](#replacing-a-provider-credential) below
   describes. The organization itself is chosen once, in setup, and cannot
   change.
3. When the provider is back, use **Refresh now** on the home page
   (`/admin/parish/parishsoft-refresh/`) rather than waiting for the next scheduled run.

**It is over when:** the refresh completes and the incident resolves. Data
entered by Families during the outage was never at risk: submissions are
stored against the snapshot and reconciled on the next refresh.

Two retried failures can also open `source_refresh_failed` once their
retries run out. The System log entry `source_provider_failed` names which
one:

- `shifted_scan`: ParishSoft's data changed while it was being read. A
  record was added between two collections' reads, a gift changed between
  two reads, or the pages moved. One is normal on a busy day, and the retry
  succeeds. The entry's `shift` names the check that fired and its
  `collection` what was being read (System logs says both in words; the
  worker's log repeats them on a WARNING line carrying `source_shift`,
  `docker compose ... logs worker | grep source_shift`):
  - `total_changed` or `repeated_identity`: records were added, deleted
    or edited in that collection while it was paged. Staff keying gifts
    or pledges (`contributions`, `pledges`) or editing Families and
    Members during the day cause it; a refresh at a quiet time, such as
    the nightly one, succeeds.
  - `dangling_reference`: a ParishSoft record points to a Family,
    Member or Ministry that ParishSoft's own lists do not include. Added
    in between, it passes on retry. If it fails every retry, on every
    refresh, a record in ParishSoft needs correcting, and no quiet time
    will help. The entry names it: `record_kind` and `record` (System
    logs: "the record: contribution 48213" and the like; the worker's
    `source_shift` line carries both too). Look that record up in
    ParishSoft by its ID and correct it there: for example, with a key
    that reaches several organizations only, a gift (`contribution`,
    `pledge`) recorded to a Family that was deleted or merged away,
    which ParishSoft's Family search no longer returns (with a key that
    reaches one organization such a gift attaches to no Family instead
    and fails nothing; see below); a Member (`member`) whose Family is
    gone; a roster (`ministry`)
    whose Ministry is gone, or a roster entry (`roster_member`) for a
    removed Member; a No-reminders WorkGroup Family (`workgroup_family`)
    the load does not hold. Then use **Refresh now**. The pages say this
    in their own words, not "data changed".
  - `order_discontinuous`: ParishSoft's row position numbers did not
    add up. Not caused by edits; if it repeats at night too, report it
    with the collection.
  - `count_mismatch`: the scan ended short of, or past, the total
    ParishSoft gave. Edits can cause it: a record deleted, or no longer
    matching, just before the last page leaves the scan short of the
    total it saw earlier, since the empty last page carries no total.
    During office hours treat it like `total_changed`; report it with
    the collection only if it also repeats at night.
  - `giving_changed`: a gift or pledge came back from the reads of two
    funds; moved to another fund in between, it passes on retry.
  - `contact_list_short`: below.

  Before a refresh or the setup final load gives up on a collection whose
  pages moved (`total_changed`, `repeated_identity`, `order_discontinuous`
  or `count_mismatch`), it reads that one collection again from its first
  page, up to 3 times within the same attempt. Each re-read logs a WARNING
  `source_provider_failed` line carrying `source_reread`
  (`docker compose ... logs worker | grep source_reread`), for example
  `{"failure": "shifted_scan", "check": "total_changed", "collection":
  "members", "reread": 1, "of": 3}`: that collection's data changed in
  ParishSoft while it was being read, and `check` says how, in the words
  above. A load that then succeeds needs nothing; its snapshot's load
  evidence counts the re-reads under `shift_rereads`. Many such lines for
  one collection during office hours mean staff are editing it; the
  nightly refresh normally reads it cleanly. When the collection is not
  read again, the same grep finds a line carrying `source_reread_stop`,
  with the same `check` and `collection`, whose `stopped` says why:
  `collection_cap` (it had its 3 re-reads), `load_cap` (the load had made
  its 10), `requests` or `bytes` (one more read would pass the load's
  request or byte bound) or `time` (the pause would reach the load's time
  bound; the line also gives `limit_seconds` and `elapsed_seconds`). The
  attempt then fails with `shifted_scan`, naming the last read's check and
  collection as above, and is retried as before.

  A pledge or gift naming a Family or Member ParishSoft no longer lists
  (typically a Family that left the parish and was removed from
  ParishSoft's Family list) no longer causes this with a key that reaches
  one organization
  ([#2921](https://github.com/epiphany40223/parishkit/issues/2921)): the
  refresh succeeds and the record is attached to no Family, like an
  anonymous gift. System health's ParishSoft refresh panel then says
  "Gifts and pledges naming a Family or Member no longer in ParishSoft's
  lists (N): not attached to any Family, like anonymous gifts." and lists
  each by date, fund, amount (gifts) and the Family or Member DUID it
  names, which staff can look up in ParishSoft. Nothing needs fixing: the
  gift is still parish income. If staff find it belongs to a current
  Family, attaching it to that Family in ParishSoft attaches it here at
  the next refresh. Operators can match the records with the worker's
  WARNING line (`docker compose ... logs worker | grep
  source_unlisted_giving`), which carries each record's ParishSoft record
  id, date, fund ID and DUIDs, never a name or amount. With a key that
  reaches several organizations such a record still fails the refresh as
  `shifted_scan`, since it could be another parish's; correct it in
  ParishSoft.

  A Ministry membership that ParishSoft holds twice (same Member, Ministry,
  role, event and start date) no longer fails the refresh either
  ([#4157](https://github.com/epiphany40223/parishkit/issues/4157)): the one
  that ends last is used, and System health's ParishSoft refresh panel lists
  the Member DUID and Ministry, so that staff can delete the extra row. The
  worker's WARNING line (`docker compose ... logs worker | grep
  source_doubled_memberships`) carries the same as numbers. One case still
  fails: in a Ministry with more than 500 roster rows, the two rows can fall
  on two pages. The refresh then fails as `shifted_scan` with
  `repeated_identity` and `ministry_roster`, at night too. Find the doubled
  membership in ParishSoft's largest Ministries and delete one of its rows.

  If full refreshes keep failing with `shifted_scan`, look for a WARNING
  `source_provider_failed` line carrying
  `source_contact_coverage`
  (`docker compose ... logs worker | grep source_contact_coverage`). It
  means the Member contact list left out many more Members than the last
  full refresh's did, so the load looked cut short. Its counts (no parish
  data) are the Members searched (`members`), the contact records returned
  (`contact_infos`), the Members the list left out (`missing`), the last
  full refresh's count left out (`baseline_missing`) and how many more are
  allowed (`allowance`). A cut-short read passes on retry; a refusal that
  repeats on every full refresh is a real change, such as a cleanup that
  inactivated hundreds of Members, which ParishSoft leaves off that list.
  Confirm the change in ParishSoft, then accept it for one full refresh
  with the loss limit override as
  [Accepting a large ParishSoft change](#accepting-a-large-parishsoft-change)
  describes (any value above `25` turns this check off for that refresh;
  `26` is enough). The accepted full refresh's count becomes the new
  baseline. The same refusal can come once after a temporary dip: if
  ParishSoft briefly left out fewer Members (say, after a fix there) and a
  full refresh recorded that lower count, the next full refresh back at the
  usual count is refused the same way. Handle it the same way.
- `provider_timeout`: ParishSoft did not answer a request in time (30
  seconds, tried 3 times), or the full load did not finish within its
  15-minute limit. If it repeats on full loads while
  ParishSoft otherwise answers, the load has grown or ParishSoft has slowed.
  Check
  how long recent full refreshes took (each refresh's task page) against
  the limit and ParishSoft's status, and report it if loads keep
  approaching the limit.

A `source_refresh_invalid` entry with `invalid_payload` ("ParishSoft returned
a record the system could not accept") is not retried, and every refresh fails
until the cause is corrected. System health then says "ParishSoft sent data
this site can't use". For gifts and pledges, the worker's log says more
(`docker compose ... logs worker | grep source_refresh_invalid`):

- **`source_refused_record`** names one gift or pledge to correct:
  `record_kind` is `contribution` or `pledge`, `record` its ParishSoft record
  id, `fund` the fund's ParishSoft ID, and `date` the contribution's date or
  the pledge's start date. Staff can't see record ids in ParishSoft, so look
  for the record by fund and date. The site shows funds by name only: if the
  campaign has several, look on that date in each of its pledge funds. A
  `date` of null means that the date itself is missing or can't be read.
  Correct the record in ParishSoft, then use **Refresh now**.
- **`source_giving_disagreement`** says that too many gifts and pledges name a
  Member of another Family: `records` of them, `of` all that name both a
  Family and a Member. The refresh is refused when they are more than 20 and
  more than a quarter, because ParishSoft then most likely sends wrong Family
  numbers, and money would go to the wrong Families. Don't correct single
  records: compare a few gifts with ParishSoft, and report it.
- **Neither.** First compare the campaign's pledge funds and comparison
  funds, on Campaign settings, with the fund list in ParishSoft: when one of
  them is gone there, every refresh is refused. Put the fund back in
  ParishSoft, or, while the campaign is still in Testing, choose another on
  Campaign settings; once it is scheduled or live, its funds are locked. Then
  use **Refresh now**. Otherwise the record isn't a gift or pledge or has no
  usable id, or ParishSoft's answer itself is wrong. If **Refresh now** fails
  the same way, report it.

A gift whose Member has moved to another Family, and a pledge with fractions of
a cent, no longer cause this
([#4166](https://github.com/epiphany40223/parishkit/issues/4166)): they are
kept, and a WARNING line carrying `source_adjusted_giving` counts them and
lists their record ids. They normally need no correction.

### Accepting a large ParishSoft change

A refresh is refused with `source_destructive_change` when a record count
(Families, Members, Ministries, roster rows, funds) or an eligibility count
(portal-eligible Families, email-eligible Families, Families with an active
head, contacts with a valid email) falls by more than 25%, or falls to zero
from any number, however small. "Before" is the count's highest value over
the full refreshes of the past week (and, for the eligibility counts, the
current data), not only the last full refresh. A drop that built up
gradually, each full refresh a little below the one before, can therefore be
refused even though no single refresh fell by 25%. A full refresh accepted
with a raised limit starts that week again; one accepted by an
Administrator starts it again only for the counts that fell. Every later
refresh is refused the same way until the drop is explained.

An Administrator handles it from the portal; the server operator's override
is the emergency path.

1. Find what fell. System health's ParishSoft refresh panel lists every
   count the refused refresh was checked on, with its before and after
   values, marking each one that fell too far (counts only, no parish data).
   The worker's log line for the refusal, a CRITICAL
   `source_destructive_change`, carries `source_loss` with the first count
   that failed (`docker compose ... logs worker | grep source_loss`).
2. Check it in ParishSoft. **Accept this change once** lists, under each
   Family, Member or contact count that fell too far, up to five example
   Families (name and Family DUID) that the current data has and the
   refused refresh lost or no longer counted: look a few of them up in
   ParishSoft. If it is a mistake or an outage there (records removed,
   organization or status fields blanked), fix it in ParishSoft and use
   **Refresh now**; nothing else is needed. The examples are deleted when
   the change is accepted, when a newer refusal or a full refresh replaces
   it, after seven days, or by a restore from a backup; the next refused
   refresh lists new ones. Ministry roster entries get no examples: when they
   alone fell too far, compare them with the end dates in ParishSoft, since many
   memberships that ended on one day all go missing the day after. A later
   end date, or none, or an After count far below what should be left means
   a real loss.
3. If the change is real, such as the parish inactivating many Families at
   once, an Administrator accepts it once on System health: **Accept this
   change once**, review
   the counts, tick "I checked this in ParishSoft, and the change is real",
   and confirm. That also asks for a full refresh, as **Refresh now** does.
   The section then says who accepted it, when, and when the acceptance
   expires, in the reader's own time zone. The next full refresh goes
   through only if no count falls below the "after" value reviewed and every
   count that was within the limit stays within it; the limit itself is not
   raised, and the Member contact list check stays in force.
4. It is over when the ParishSoft refresh panel no longer shows the refusal:
   the accepted full refresh was promoted. Nothing needs undoing. The
   acceptance ends by itself when a full refresh is promoted, when a new
   refusal is recorded, or after 24 hours.

What the section can say instead:

- **"This changed since you looked; review it again."** A newer refusal, or
  a promoted full refresh, replaced the one reviewed. Review the counts now
  shown, check them in ParishSoft again, and accept that refusal if the
  change is still real.
- **The acceptance ended before a full refresh used it.** A refusal is
  accepted only once. Use **Refresh now**; if the full refresh is refused
  again, accept the new refusal. A refresh that fell further than the counts
  reviewed is refused as well, with a new refusal to review.
- **A refresh that found no Families or no Members can never be accepted.**
  It is refused at any limit, by design, because it almost always means
  ParishSoft could not be read properly. Check the connection and the key,
  as [ParishSoft outage](#parishsoft-outage) describes.

**Emergency path: the operator override.** When no Administrator can use
the portal, or for a refusal the portal's acceptance does not cover (the
Member contact list below), the server operator can accept a change for one
refresh by recreating the worker with a higher loss limit, in percent
(`100` accepts any drop; a load with no Families or Members is still
refused), then using **Refresh now**. Do it in a root shell, since `sudo`
before `docker` drops the limit
([what `...` is, and why](stewardship-deployment-runbook.md#commands-and-generated-paths)):

```text
PARISHKIT_SOURCE_MAX_DROP_PERCENT=100 docker compose ... up --detach --force-recreate worker
```

Wait until the full refresh that **Refresh now** started has completed.
Its status under **Refresh now** shows it finished, and
on `/admin/parish/parishsoft-refresh/` the "ParishSoft data as of" time
(the last full refresh's start) moves past the moment you clicked, with no
"A full refresh is running now". While a campaign is set up, that page is
the wizard's **Load ParishSoft data** step: it says "Refreshing from
ParishSoft…" until the refresh ends, then "The campaign's ParishSoft data
is loaded.", and the time stands after the number of Families ("as of").
If the refresh is refused again, the step says "The last refresh from
ParishSoft did not finish."; **See what went wrong** opens its Background
task.
Later refreshes also compare with the
recent full refreshes, and only the accepted full refresh starts that
comparison again, so removing the override before it completes gets the
next refresh refused again. Only then recreate the
worker without the variable, so the 25% limit applies again:

```text
docker compose ... up --detach --force-recreate worker
```

The same override, for one full refresh, also accepts a large rise in the
Members the contact list leaves out (`shifted_scan` with
`source_contact_coverage`, under
[the refresh failures above](#parishsoft-outage)):
any value above `25` turns that check off for that refresh.

A malformed value keeps the 25% limit. The accepted refresh records the
limit it used in its manifest. While any limit other than 25% is in effect,
the worker logs a WARNING line carrying `source_max_drop_percent` at the
start of every refresh, so a forgotten override shows in its log.

## Replacing a provider credential

An Administrator replaces a key on the integration's own settings page. No
server step is needed; the
[credential installer guide](stewardship-credential-installers.md#replacing-an-integration-key-from-the-web)
describes the design.

1. Open **Integrations**, then the provider's page
   (`/admin/system/integrations/<target>/`). Paste the new key in its field and select **Save**. The key is sealed at
   once and never shown again.
2. The page follows the change: "Checking and installing the new key", then
   "Switching to it now", then "Key updated." The isolated installer checks
   the key with the provider first and sends no message. A rejected key says
   so, and the previous key stays in use, with the settings it had: a mailbox
   or channel saved with the key is not applied either.

   A check that does not finish is undone after an hour, but only by that
   provider's own installer. If the page stays at "Checking and installing the
   new key" for longer, check that its service
   (`credential-installer-google-workspace`, `credential-installer-parishsoft`
   or `credential-installer-slack`) is running, and start it. Until the check
   ends, or until five minutes after that hour, no settings change can be
   applied, not even a correction of the mailbox or channel saved with the key.

   After that the page says in red that the key change did not finish and is
   not undone yet, and other settings changes go through. Start the service
   then too, at once if the page says that refreshes, email or alerts are
   stopped: only the service puts the previous key back. It never installs the
   late key. No new key can be saved until the page says that the change was
   undone; then paste the key again.

   If the service runs and the red line stays, read that service's log. After a
   restore of a backup set made before 1.56.0, the working file can be a key
   that the restored database had not finished recording. The service refuses it
   on every pass, and the integration stays stopped. If no `.replacement.json`
   is beside the file, stop that service, put back
   `credentials/<target>/credential` unchanged from a backup set made before
   that key was saved (owner `10001:10001`, mode `0600`), and start the
   service: it records the change as undone. Otherwise restore another set.

   If a new key is refused because the server's clock is behind, correct the
   server's date and time. If they are right, the clock was ahead when the last
   key was saved, and the refusal says from when a key can be saved again. If
   that is far ahead, nothing on the server shortens it: report it as an issue.
3. If the page (or the Admin home page) instead says in red that switching to
   the new key did not finish, select **Finish switching to the new key** right
   away and confirm. After 15 minutes in this state `mail-dispatch` also logs
   `installer_request_failed` with `credential_switch_unfinished` at ERROR.
   The new key is already installed, so until it is selected the integration
   stops: ParishSoft refreshes are refused, and email waits (it is held, not
   failed, and goes out once the switch finishes). This happens when another
   settings change was applied first; **Finish switching** repeats the switch
   on the current settings.
4. Re-run the smoke check to confirm.

Avoid replacing the Google Workspace or ParishSoft key while campaign mail is
sending. The ParishSoft organization is chosen once, in setup, and cannot
change; a new ParishSoft key must reach it.

## Replacing the Google sign-in client

For when the client or its secret was lost, deleted or seen by others. Only
signing in to the Admin portal uses it: Families' codes and links and all email
go on. This is done on the server, by its file; no page does it. *Not tried by
hand.*

Work in a root shell (`sudo -i`): `docker compose ls --all` shows the project
and its Compose file, and `docker compose ...` below means
`docker compose -f COMPOSE_FILE -p PROJECT`.

1. On a server with the updater, see that no update runs:
   `fuser -v /run/parishkit-server.lock` names no process.
2. In Google, open the client and add a new secret, which works soonest. If
   the client is gone, [make a new one](stewardship-google-setup.md#4-create-the-oauth-client):
   the site takes a new client ID too, but Google may need from five minutes
   to some hours before it works.
3. Make the [two-field file](stewardship-google-setup.md#the-file-the-host-needs),
   copy it to the server, go to its folder there (`cd`), and check it:
   `jq keys google-oauth.json` must show `client_id` and `client_secret` and
   nothing else.
4. Keep the old file, with its owner and mode, and put the new one in place
   (`RUNTIME_ROOT` is `/opt/parishkit`, unless yours differs, or the deployment
   YAML names another path for the file):

   ```sh
   cp -p RUNTIME_ROOT/credentials/google_oauth/credential /root/google-oauth-old
   install -o 10001 -g 10001 -m 0600 google-oauth.json RUNTIME_ROOT/credentials/google_oauth/credential
   ```

   Run the `cp` once only: repeated later, it would replace the old file's copy
   with the new file. If it says that there is no old file, go on.
5. `web` reads the file only when it starts, so make its container again. The
   site is away for about a minute:

   ```sh
   docker compose ... up --detach --wait --no-deps --force-recreate web
   ```

   If it doesn't become healthy, the site is closed for Families too. Read
   `docker compose ... logs --tail 50 web`: most likely the new file has another
   form, owner or mode. Then put the old file back, and give the command above
   again, which opens the site:

   ```sh
   cp -p /root/google-oauth-old RUNTIME_ROOT/credentials/google_oauth/credential
   ```

   Correct the new file, and repeat from the `install` in step 4.
6. Check it:

   ```sh
   docker compose ... exec -T web pk-stewardship smoke --config RUNTIME_ROOT/config/services/web.yaml --target google_oauth
   ```

   It must print `"credential": "valid"`, and a `redirect_uri` that is exactly
   the one at the client in Google. This does not ask Google, so also sign in,
   in a private window. If Google refuses the redirect address or doesn't know
   the client, compare both, and wait if they are new.
7. Once you can sign in, delete the old secret at Google, and both copies on
   the server: `rm /root/google-oauth-old google-oauth.json`.

Whoever is signed in stays signed in. The site's HTTPS certificate has nothing
to do with this file. A restore brings back the backup's file: then do this
again.

## Pausing and resuming delivery

Pausing holds all unsent live mail, Family messages, submission receipts and
daily and weekly Admin reports alike, while the portal and the Family form
stay open; Families can still submit, and their confirmations are held too.
It is the tool for a provider outage, a content mistake found after the
schedule started, or any moment when mail must stop now. The controls exist
only for the current Production campaign.

1. Open the **Pause and resume mail** page (`/admin/mail/controls/`).
2. Choose **Preview pause**, give the reason, and confirm with the fresh
   preview. Messages already being submitted may still reach the provider and
   cannot be recalled; everything else unsent is held, and new mail created
   while paused is held as it is created.
3. Fix the cause. The page and the Admin banner show the held, submitting and
   unknown counts.
4. To resume an active campaign:
   1. Clear what the page refuses to resume over: every message still being
      submitted must finish, every unknown delivery must be resolved (below;
      the unknown count also includes messages awaiting an idempotent
      retry), report preparation must reach its safe point, and any blocked
      Family group on the **Overdue Family email** panel must be
      resolved. A change to an email, a date or the sender's settings that is
      not applied yet holds it too: wait until **Change status** says Applied.
      Once nothing has held that change for 20 minutes, the page only warns
      that email goes out without it. Preview resume is
      unavailable while an activation
      catch-up is incomplete, including one whose preparation has failed: if
      the **Production activation** page shows a failure, choose
      **Retry** there and wait for **Campaign active. Initial campaign
      mail is prepared.** A report preparation that has *failed* never
      reaches its safe point by itself: find the failed daily or weekly
      report task on the Background work page (`/admin/system/background/`; the
      home page lists only the latest five failures of the past day), fix
      its cause (usually ParishSoft
      availability), choose **Retry report work** on the task's page, and
      wait for it to complete.
   2. The **Provider and sender check** panel says whether a sender check is
      needed. After an ordinary pause it says none is, and you go straight
      to step 3. After sender trouble it says why one is needed, and
      Preview resume stays unavailable until it passes: choose **Preview and
      send a test to the configured Testing recipient**, send the test on
      the campaign mail page, go back to **Pause and resume mail**, and
      reload until it says when the sender was checked and when to resume
      before. That check lasts 30 minutes, and the preview and the
      confirmation both check it again
      ([rule](../specs/stewardship/admin-portal/spec.md#live-delivery-pause)).
   3. Give the reason and choose **Preview resume**. Review the exact
      preview: overdue invitations and reminders are coalesced (redundant
      slots coalesced, inapplicable ones skipped), overdue daily or weekly
      reports each become one report obligation, every held receipt is
      released, and future work keeps its original due time.
   4. Choose **Confirm resume of live delivery**, within five minutes of
      the preview. Every input is checked again;
      anything that changed cancels the confirmation without releasing mail,
      and you preview again. If the confirm button is missing, or the page
      comes back saying that the numbers changed (each Family that answers
      changes them) or that the preview is out of date, nothing was sent:
      preview again and confirm soon. If the page comes back saying a sender
      check is needed, send a test as in step 2 first.

If the campaign closes while delivery is paused, resuming no longer applies:
invitations and reminders follow the ordinary close policy and cannot be
released, and the page instead offers to resolve the held receipts and Admin
reports by type: release the ones that should still go, after the same
sender check, and cancel the rest with a reason. A type cannot be cancelled
while any of its messages is still submitting or unknown, and no resolution
at all (release, cancel or clear) is accepted while a
daily or weekly report is still being prepared: wait for it to finish, and
if its preparation has failed, retry it from the Background work page as in
step 4.1 above. Every resolution (release, cancel or clear) is confirmed
within five minutes of its preview, and a release also needs the sender
test, all in one go as for a resume. If the page comes back saying "Your Confirm
released and cancelled nothing.", the preview expired or something it relied on moved
(report preparation started, or the held messages changed): do what the page
says, then preview again. If it says that a sender check is needed, recover as
for a resume. This does not reopen Family access.
Held invitations and reminders are cancelled by the mail worker under the
close policy; one with no delivery task left (usually because its
preparation failed) has no worker to do that, so the page counts it and
every resolution cancels it the same way
([review ledger](stewardship-closed-stranded-family-reviews.md)). A
resolution clears the pause only when it leaves nothing else held,
submitting or unknown. When such invitations and reminders are all that is
held, or the last unknown delivery is reconciled afterwards, choose
**Clear a fully resolved pause (select no types)**: release and cancel
need a selected type with held messages.

The [delivery pause guide](stewardship-delivery-pause.md) is the design; the
[delivery journal](stewardship-delivery-journal.md) explains what the
deliveries page shows. Do not stop the `mail-dispatch` container as a way to
pause: the pause is durable and audited, a stopped container is neither, and
its work resumes the moment it restarts.

## Restarting the host

Pause mail before a planned restart of the host or of Docker. With the default
settings, each of the two mail senders (`mail_consumers`) hands over up to 20
Family emails (`bulk_send_batch`) at a time, so a restart in the middle of a
send can leave up to 40 emails
[not sure they arrived](#messages-in-delivery_unknown), each to be settled by
hand. A scripted upgrade gives the services time to finish what they hold; a
restart of the host may not.

1. [Pause delivery](#pausing-and-resuming-delivery).
2. Wait until **Pause and resume mail** shows 0 for **Still sending (handing
   to the mail service)**: a pause cannot stop those.
3. Restart the host, and check that the site and System health are well.
4. Resume delivery.

## Messages in `delivery_unknown`

A message enters `delivery_unknown` when the provider was asked to send it
and did not confirm or deny within the attempt, so the application cannot
know whether a Family received it. Automatic retry stops for that message, a
warning is recorded, and the Background work page shows the Admin-only link
to the unresolved rows. The
[background-processing specification](../specs/stewardship/background-processing/spec.md)
owns the policy for each kind:
[invitations and reminders](../specs/stewardship/background-processing/spec.md#family-invitations-and-reminders),
[receipts](../specs/stewardship/background-processing/spec.md#submission-confirmation)
and [Admin reports](../specs/stewardship/background-processing/spec.md#administrator-report-emails).
The guides linked in step 3 own each kind's resolution workflow.

On **Sent mail**, choose the Delivery filter **Needs attention** (or **Not
sure it arrived — review needed**) and open each message. Its page says at
the top what happened and what to check, and asks one question
([Mail message page](../specs/stewardship/admin-portal/spec.md#mail-message-page)):

1. Do the check the page names: look in the delegated mailbox's Sent
   folder, or the Google Workspace email log search, for that email to the
   addresses it names, sent around the time it names. A copy in the Sent
   folder shows that it was sent. No copy there shows nothing, since the
   mailbox keeps one only when
   [comprehensive mail storage](stewardship-google-setup.md#turn-on-the-smtp-relay-service)
   is on: only the email log shows that it was not sent.
2. Answer **What did you find?**, writing in the note what you saw:
   - **It was sent** → **Mark as delivered**: the message is delivered and
     its occurrence completes.
   - **It was not sent**, then **Send it again?**
     - **Yes** → tick that the recipient could get a second copy →
       **Send it again**: a new attempt under the same occurrence. During a
       pause it waits with the paused mail, and resolving it lets the
       resume proceed.
     - **No** → **Record as not sent**: recorded as a failed delivery, as if
       the provider had refused it, with no address suppressed. A
       paused campaign can then resume. You can still send it again later
       from its page, under the ordinary rules. An invitation or reminder
       can also go to that Family again once its text is corrected, or with
       **Send to the rest**, but a reminder no longer once a later one has
       reached the Family.
   - **I can't tell yet** → **Save note**: the message stays unresolved,
     blocks schedule edits for its occurrence and stays listed until you
     answer again. Leave it so until somebody can look in the email log.
     The one exception, for an email to a Family: mail is paused or halted,
     or a corrected text waits, and nobody can tell. The message then
     blocks the resume (in Production), the clearing of the halt or the new
     text, and so every other Family. If a corrected text waits, pause mail
     first, or the old text can go out. Then answer **It was not sent** and
     **Yes**: at worst that one Family gets the email twice. Write in the
     note that nobody could tell
     ([#4113](https://github.com/epiphany40223/parishkit/issues/4113)).
     Where **Yes** is unavailable because the send was stopped, the same
     holds with **No**, also when the message only holds up **Send to the
     rest**: that then emails this Family too, at worst a second time. Where
     the Family has answered or can no longer be emailed, the campaign has
     ended, or the Family skips this reminder or has a later one, **No** sends
     nothing and frees the others. For any other reason, look in the email log.

     The same holds for an email that is not to a Family
     ([#4118](https://github.com/epiphany40223/parishkit/issues/4118)), while
     mail is halted or, for a report, paused in Production or a change to the
     emails waits. Write in the note that nobody could tell:
     - **A report:** **It was not sent** and **No**. After a pause in an
       open campaign, the resume makes a scheduled report again, unless the
       report itself is paused. If it doesn't come, send it again from its
       page once mail is running. At worst it arrives twice.
     - **A test** (of a report, or to a chosen Family): **It was not sent**
       and **No**, also when it holds up another test or go-live.
     - **A Ministry leader email:** **It was not sent**. Once mail is
       running, apply the Email Ministry leaders review again on the Users
       page.
     - **A system notice:** **It was not sent**. It is not sent again.
3. An answer the rules do not allow now is shown unavailable with its
   reason (for example "The Family has already responded" or "Campaign
   email is paused"); choose another answer. The per-kind rules for
   sending again, and what a pause or a closed campaign does with the
   resent copy, are in the
   [background-processing specification](../specs/stewardship/background-processing/spec.md)
   and the guides for
   [invitations and reminders](stewardship-family-mail-resolution.md),
   [receipts](stewardship-submission-receipts.md),
   [daily](stewardship-daily-digests.md) and
   [weekly](stewardship-weekly-digests.md) reports, the
   [paused resend](stewardship-paused-resend.md) and
   [recording as not sent](stewardship-unsent-resolution.md).

When the Google Workspace email log shows that many of them were not sent, answer
for all of them at once on Sent mail: choose **Not sure it arrived** under
Delivery, tick them (or use **Select all N matching**) and choose **Record
as not sent**, after one review and with one note
([Sent mail bulk actions](../specs/stewardship/admin-portal/spec.md#sent-mail-bulk-actions)).
A failed report whose recipient is still an Administrator holds its report
open until it is sent again; on a campaign closed while paused, remove a
recipient who should no longer be an Administrator through the ordinary
configuration change before you resolve the held reports by type, so the
report can record its skip
([unsent resolution guide](stewardship-unsent-resolution.md)).

Never resend outside the portal, never resolve without a note, and never answer
**It was sent** for a message the provider shows was *not* sent, even to unblock a resume: record it as not sent instead. The
note and the resolution are the only record of why a Family got one message,
two or none.

## Outside monitor

**Why.** The scheduler and the worker make the alerts, and the database holds
them. If one of them stops, on the day the invitations go out for example,
no alert comes: not of that, nor of anything after it. The site's pages may
still open. An outside monitoring service notices, because it asks the site.

**What you do, once, before launch.** Any uptime monitoring service will do, such
as UptimeRobot. Enter:

| Setting | Value |
| --- | --- |
| Address | the public origin with `/status`, for example `https://stewardship.example.org/status` (with `https`, and no `/` at the end) |
| Kind of check | HTTP or HTTPS, method GET or HEAD |
| Good answer | status 200. Every other answer, or none within 10 seconds, is a failure |
| How often | every minute; every five minutes at most |
| Alert after | three failures in a row when it asks every minute; two in a row when it asks every five minutes. Where the service counts minutes instead: two minutes, or five. If it asks again at once to confirm a failure, let it wait at least 30 seconds, since an answer is kept for 15 |
| Alert whom | the server operator and a second person, at addresses that don't depend on this site: a text message or an app, besides email |

Then open the address in a browser: it says `ok`. Keep the check of the
[certificate](#certificate-expiry) as well.

"Not ok" means that the database, Valkey, the scheduler, the worker or the
mail sender does not answer or keeps restarting, that the scheduler fails at
all it does, that the server's disk is nearly full, or, in Production with a
campaign scheduled or open, that the mail sender is halted or that a mail outage
has let no email out for an hour. With a check every minute you hear of a
stopped service in six to seven minutes; with one every five minutes, in up to
about 13. The answer never says which part it is, because anyone can read it.

It says nothing of mail that Google limits, a refused email that halts nothing,
mail that waits after an outage of less than an hour, mail that a person paused,
a halt or an outage in Testing, a single task that hangs or a failed ParishSoft
refresh. Those are on System health or in the alerts.

**The disk.** "Not ok" comes only when it is nearly full (less than 5% free,
but at least 2 GB and at most 5 GB), since the site may then soon stop. It
ends as soon as the disk has 2 GB more than the limit, or ten minutes after it
was last below it. The earlier warning, a disk that is low, stays with System
health, Home and the alert, which Administrators get at once when the disk is
nearly full and otherwise after an hour. A disk so full that the site stops
sends no alert, and the monitor may be the first to tell. Keep the server's own
monitoring of the disk, above all if the database, the backups or Docker's
images have
[a disk of their own](../specs/stewardship/operations/spec.md#free-disk-space),
which System health, the alert and this address don't measure. If the settings
put the database on another path, this address judges no disk at all. A small
disk that holds only the reports or the uploaded files is judged like any
other, so keep more than 4 GB free on it.

On the day of a send, also watch the campaign's send progress and **Mail** on
System health: `ok` means that the services run, not that emails arrive.

**During an update.** The site stops its background work, and then its pages,
while it updates. An ordinary update is usually over before the monitor has
counted enough failures; a longer one is reported and, some minutes later,
that all is well. That needs nothing. If the new images leave the disk nearly
full for a while, "not ok" can last up to ten minutes longer. Before an update by hand, pause the
monitor or set a maintenance window in it, and turn it on again afterwards.

**When the alert comes.**

1. Open the address yourself. `ok` means that it is over: go to step 5.
2. If the page says "We're updating the site", an update may be running. Wait
   for it. With its backup and the off-site copy it may take an hour or more,
   and longer if it goes back to the release before. If the page still says so
   after an hour, first see on the server whether the update still runs, and
   start nothing by hand until you know:

   - Run `sudo fuser -v /run/parishkit-server.lock`. If it names a process, an
     update, or another tool that changes the server, still runs. Let it end by
     itself: stop nothing and start nothing. See how far it is with
     `sudo tail -n 40 /var/log/parishkit/stewardship-update.log` and in the
     newest `/var/log/stewardship-upgrade-*.log` (or
     `stewardship-rollback-*.log`), and ask again every few minutes.
   - If it names no process, or says that the file does not exist, no update of
     the updater runs. An upgrade or a rollback by script may still run: on a
     server without the updater it doesn't take this lock. Wait until
     `ps -eo pid,etime,args | grep '[s]ha256:'` shows nothing and
     `sudo docker ps` shows no container with `-upgrade-` or `-rollback-` in
     its name. Then read the last lines of the newest of these logs: the
     update log, if there is one, `/var/log/stewardship-upgrade-*.log` and
     `/var/log/stewardship-rollback-*.log`.
   - If they say that an update of the updater failed or was stopped part-way,
     do what they say, with
     [On a server with the updater](stewardship-deployment-runbook.md#on-a-server-with-the-updater).
     Start a service by hand only with a command that they give: it may be
     stopped on purpose.
   - After an upgrade or a rollback by script, do as
     [If an upgrade was interrupted](stewardship-deployment-runbook.md#if-an-upgrade-was-interrupted)
     says.
   - If no update was under way, the site has stopped for another reason: go on
     with step 4.
3. If the site opens, sign in and open **System health**. **Version and
   services** and **Mail** name what is not running, and the first says when
   the disk is nearly full: then [free some space](#when-the-servers-disk-is-full)
   at once, before you restart anything. If Mail says **Halted**,
   do not restart anything: follow
   [mail-provider outage](#mail-provider-outage), where step 5 has an
   Administrator clear the halt. A restart of `mail-dispatch` lifts it
   unseen and tries an email again. If nothing else is wrong there and Mail says
   that sending is paused after an outage, that is the cause: follow the same
   steps, from step 1. Sending goes on by itself once the cause is gone, and "ok"
   comes back with the first email. If you pause the mail, "ok" comes back within
   half an hour, though the outage may last. If the site does not open, or nothing opens, go on.
4. If an update may be running or did not finish, do step 2 first. Then see on
   the server what runs and why something does not. Work in a root shell
   (`sudo -i`): `docker compose ls --all` shows `PROJECT` and `COMPOSE_FILE`
   ([if it shows nothing](stewardship-deployment-runbook.md#commands-and-generated-paths)).

   - `docker compose -f COMPOSE_FILE -p PROJECT ps` lists the containers.
   - `docker compose -f COMPOSE_FILE -p PROJECT logs --since 48h web | grep outside_status_`
     shows when each part failed. A line is written once, when the failure
     starts, so the last lines count. `outside_status_check_hung` means that
     the check itself did not end: most likely the database or its disk hangs.
     `outside_status_disk_nearly_full` means that the disk needs space.
     `outside_status_mail_outage_lasts` means that the mail service could not be
     reached for an hour: follow [mail-provider outage](#mail-provider-outage).
     `outside_status_mail_outage_unread`, a warning, means only that the check
     could not tell whether there is such an outage.
   - If `ps` shows a container as Restarting, or up for only seconds each time
     you look, read why first, with
     `docker compose -f COMPOSE_FILE -p PROJECT logs --since 1h SERVICE`.
     Starting it again does not help.
   - If the site was away for only seconds, the server may have run out of memory:
     the proxy, `caddy`, is then ended and starts again by itself, and nothing
     stored is lost. `docker inspect --format '{{.RestartCount}} {{.State.StartedAt}}' CONTAINER`,
     with its name from `ps`, shows how often it started again by itself and when
     it last started (in UTC). `journalctl -k --grep 'killed process'` names what
     the kernel ended since the server started. If `caddy` is there more than
     once, find what fills the memory, or give the server more.
   - `df -h` shows whether a disk is full. If so,
     [free some space](#when-the-servers-disk-is-full) before you restart
     anything.
   - Unless an update is running or did not finish (step 2), start a container
     that stopped with
     `docker compose -f COMPOSE_FILE -p PROJECT up --detach --no-deps SERVICE`,
     and restart one that runs but does not report with
     `docker compose -f COMPOSE_FILE -p PROJECT restart SERVICE`.
   - If PostgreSQL or Valkey stopped, start it first in the same way, as
     `postgres` or `valkey`. Wait until `ps` shows it as healthy, then look at
     the others again.
   - To restart the whole server, follow
     [Restarting the host](#restarting-the-host). Leave out its pause of the
     mail if the site does not open.
5. Emails and tasks that were due go on by themselves once the services run.
   Check on the campaign's send progress that they do.

### When the server's disk is full

1. Move large files that aren't ParishKit's to another place, or enlarge the
   disk. Delete nothing under the runtime root (`/opt/parishkit`, unless yours
   differs), above all no backup set. Never run a `docker ... prune`: it can
   remove the release you may have to go back to.
2. `df -h` must show free space again. Only then start what stopped, as step 4
   above says, or go on with the update that failed.

## One visitor overloads the site

**What you see.** Pages are slow or don't open, but `docker compose ... ps`
shows every container up and healthy, the disk has space and no update runs.
Rule those out first with step 4 of the [outside monitor](#outside-monitor). A
site that is slow while emails go out is usual: many Families come at once,
each from an address of its own. The site's logs hold no visitor's address, on
purpose, so look at the open connections.

**What you do.** Work in a root shell on the server
([the words in capitals](stewardship-deployment-runbook.md#commands-and-generated-paths)).

1. Count the open connections of each address. The first command prints a
   number (another one after Caddy restarts); put it in the second as `NUMBER`:

   ```sh
   docker inspect --format '{{.State.Pid}}' $(docker compose -f COMPOSE_FILE -p PROJECT ps --quiet caddy)
   nsenter --target NUMBER --net ss -Htn state established '( sport = :8080 or sport = :8443 )' \
     | awk '{print $NF}' | sed 's/.*ffff://; s/]*:[0-9]*$//' | sort | uniq -c | sort -rn | head
   ```

   Each line is a count and an address, the most first. Run the second command
   again after a minute. Go on only if the same address stays far above all
   others. If none does, this list can't tell you whom to block: call the hosting
   provider.
2. Find out whose address it is, for example at
   [ARIN](https://search.arin.net/). Never block:

   - **A service in front of the site**, such as Cloudflare. If nearly all
     connections come from one address, it may stand for everybody.
   - **A service that the site uses:** Google, ParishSoft or the mail service.
   - **`127.0.0.1` or a private address** (`10.`, `172.16.` to `172.31.`,
     `192.168.`). In the parish's building it is a computer or the router there:
     find that. At a hosting company it is most likely Docker's own, for all who
     come over IPv6. If `nslookup -type=AAAA` with the site's name shows an IPv6
     address, have that DNS record removed. If it shows none, no Family needs
     IPv6: take **All IPv6** out of the provider's firewall rules for ports 80
     and 443, and count again after some minutes.

   A school, an office, a mobile network or a mail provider's link scanner can
   also stand behind one address, and a block shuts out everybody there. Then
   block it only while the site is unusable, and tell the office.
3. Write down the address, the time and where you block it, and set a reminder for
   tomorrow. Block it first in the hosting provider's firewall, if one with Deny
   rules already protects this server; otherwise go to step 4. Don't set up a new
   one now: it refuses all that it doesn't allow, ssh too. At DigitalOcean, open
   **Networking**, **Firewalls**, the firewall's name, **Add inbound rule**, and
   choose Type **Custom**, Protocol **TCP**, Port `443`, Action **Deny**.

   **Under Sources, first remove All IPv4 and All IPv6 with "clear all": with
   Deny they shut out everybody.** Then enter the address. Look at the whole rule
   once more, one address and Port `443`, before you save it. Open the site from
   another network at once: if it doesn't open and did before, delete the rule.
   Then add the same rule for port `80`. Connections already open stay open: if
   the site isn't better within a few minutes, do step 4 too.
4. Block it on the server, for all of Docker's containers (a `ufw` rule doesn't
   hold for them). If the first command prints nothing, stop and call the hosting
   provider: the rule would do nothing. If it prints `-A FORWARD -j DOCKER-USER`,
   add the rule with the second:

   ```sh
   iptables -w 5 -S FORWARD | grep DOCKER-USER
   iptables -w 5 -I DOCKER-USER -s ADDRESS -j DROP
   ```

   It works at once, normally also on open connections, and doesn't touch ssh. It
   outlasts a restart of Docker but not of the server: add it again after one.

**How you know it works.** The site opens from a phone that isn't on the blocked
network, and the address leaves the list of step 1 within some minutes.

**Take it back** the next day, or at once if a Family is shut out. At the
provider, choose **Delete rule** in the **…** menu of both Deny rules; it doesn't
ask again. On the server, use the same words with `-D`, then look that the rule
is gone. Count again after some minutes, and block it again if it is back.

```sh
iptables -w 5 -D DOCKER-USER -s ADDRESS -j DROP
iptables -w 5 -S DOCKER-USER
```

**When to stop and call the hosting provider.** Many addresses stand out, a new
one takes over after each block, the site stays slow with the address gone from
the list, or the server doesn't answer over ssh.

**What not to do.** Don't empty `DOCKER-USER` or restart the server to get rid of
a visitor. Don't put an address in a GitHub issue: it can point to a person.

## Certificate expiry

**What you see.** Normally nothing. `caddy` obtains the site's certificate from
Let's Encrypt and renews it automatically, well before it expires (about a
third of its lifetime ahead). The generated Caddyfile names Let's Encrypt as
the site's one ACME issuer (`issuer acme` with the Let's Encrypt directory), so
Caddy's default issuers, which could fall back to ZeroSSL, are not used; the
deployment sets no ACME email either, and Caddy adds its ZeroSSL fallback
only when one is set. There is no second issuer, so if renewal keeps failing
(DNS no longer points at the host, port 80 or 443 blocked, a Let's Encrypt
outage or rate limit), the certificate eventually expires and every browser
refuses the site: Families cannot open their links and Administrators cannot
sign in. The application raises no alert for this,
because the failure is in front of it.

**What you do, once, before launch.** Watch the certificate from outside the
host:

1. Have the [outside monitor](#outside-monitor) of `/status` also check the
   certificate's expiry, or another monitoring service if it can't, and alert
   the operator and a second person when fewer than 14 days remain. A
   healthy renewal never lets it get that close, so the alert means renewal is
   failing, with two weeks to fix it. Most uptime services include this check.
   The `/health/` paths are not served publicly, and `/` answers 503 on a healthy
   site while the Family portal is closed, so use neither.
2. To check by hand from any computer:
   `echo | openssl s_client -connect HOST:443 -servername HOST 2>/dev/null | openssl x509 -noout -enddate`
   prints the expiry (`notAfter=`).

**When the alert fires.**

1. Read the proxy's log on the server, in a root shell
   ([the words in capitals](stewardship-deployment-runbook.md#commands-and-generated-paths)):
   `docker compose -f COMPOSE_FILE -p PROJECT logs --since 48h caddy`. Caddy
   logs each failed renewal with the reason.
2. Check the usual causes: the DNS `A` record still names this host (and no
   `AAAA` record exists; see the
   [deployment runbook](stewardship-deployment-runbook.md#before-you-start)),
   TCP 80 and 443 still reach the host from the Internet, and the
   [Let's Encrypt status page](https://letsencrypt.status.io/) shows no
   outage. Fix what is wrong; Caddy retries by itself, so there is nothing to
   restart once the cause is gone.
3. Confirm with the hand check above that `notAfter=` now shows a later date
   than before: the renewed certificate's own expiry date.

**What not to do.** Do not delete or empty Caddy's data directory
(`RUNTIME_ROOT/run/persistent/caddy/data` by default) to force a new
certificate: it holds the ACME account and current certificate, and Let's
Encrypt allows only a few new certificates for one name per week (the
[runtime guide](stewardship-runtime.md) explains why that state is kept).

## Withdrawing published campaign artwork

Use this when an image selected as campaign artwork (a banner or section icon)
must stop being shown, for example a photo used without permission.

**What the system does by itself.** Once an activated campaign configuration
names an image, its public address (`/branding/ASSET.png`) serves it to anyone
with the address, and browsers and email providers may keep a copy for up to
a year. Replacing the image in the campaign only changes pages and emails
from then on: every configuration that ever named the image keeps it on the
server, so earlier emails still show it. There is no withdraw button.

**What you do.**

1. In the Admin portal, replace or remove the image in the campaign's artwork
   and apply the change, so new pages and emails stop naming it.
2. Find the image's storage folder. Its address ends in the asset ID; look up
   its bundle as the database superuser, in a read-only session, from a root
   shell on the server
   ([the words in capitals](stewardship-deployment-runbook.md#commands-and-generated-paths)):
   `docker compose -f COMPOSE_FILE -p PROJECT exec -T -e PGOPTIONS='-c default_transaction_read_only=on' postgres psql -U pk_stewardship_operator -d DATABASE -At -c "SELECT bundle_id, label FROM stewardship_branding_asset WHERE id = 'ASSET'"`.
3. On the host, move the file out of the served tree into a private folder
   outside the runtime root (do not only rename it inside the folder):
   `RUNTIME_ROOT/run/persistent/media/branding/BUNDLE/LABEL.png`, where
   `BUNDLE` is the bundle ID without dashes. Keep it private (owner-only).

**How you know it is over.** The image's address no longer returns the
picture: the server answers that it is temporarily unavailable, as it does for
any image it cannot verify, and pages and emails that still name it show no
image.

**What not to do.** Do not edit or delete database rows: configuration history
is append-only. A copy already fetched by a browser or an email provider
cannot be recalled. Backups still hold the file, so a restore brings it back:
repeat step 3 after any restore.

## Keeping a Family from getting Reminders

Use this when a Family should not get the campaign's Reminder emails, for
example a second ParishSoft Family record kept for a staff member who already
responded as a parishioner (#861).

**What the system does by itself.** If the campaign names a Reminder
WorkGroup, every ParishSoft refresh reads which Families are in that Family
WorkGroup. A Family in it gets no Reminders:
each one is skipped when it is planned, and one already prepared is not sent.
Nothing else changes. The Family still gets the invitation, receipts and
confirmations, keeps its code and link (emailed codes and links are never
changed), can still respond, and counts in every report. The Family's
timeline says "Reminders skipped: in ParishSoft WorkGroup …", and the Mail
queue's Family send progress panel counts the skipped Reminders separately.

**What you do.**

1. In ParishSoft, create one Family WorkGroup for this campaign, for example
   "Active: Stewardship 2027" (Families, then WorkGroups; any name works, but
   a new one each year keeps last year's list from carrying over by
   accident). Add each Family that should get no Reminders. Staff can add or
   remove Families there at any time without touching any other field.
2. In the Admin portal, open Campaign setup, then **No-reminders WorkGroup**.
   Type the WorkGroup's name as ParishSoft shows it (capital letters and
   spaces at the ends do not matter), preview and apply the change. It can be
   changed while the campaign is live.
3. Wait for the next ParishSoft refresh, or use **Refresh from ParishSoft**.
   Daytime refreshes wait while a Family email send is in progress, so make
   ParishSoft changes before a Reminder's preparation starts (two hours
   before it is due) when you can; a Family added later is still skipped at
   send time once a refresh has read it. After an edit to the name, even of
   its capitals, the Families the newest refresh found in the previous
   WorkGroup are still skipped until the next refresh reads the new name, so
   run **Refresh from ParishSoft** after every edit. Clearing the name stops
   skipping at once.
4. Check it against live ParishSoft right after the deploy, and well before
   the night a Reminder is prepared (preparation starts two hours before it
   is due): set the name, run **Refresh from ParishSoft**, and confirm that
   the No-reminders WorkGroup page shows the number of Families you expect. While
   a name is set, a failure of ParishSoft's WorkGroup calls fails the whole
   refresh, so a refresh that fails right after setting the name points at
   the WorkGroup read.

**How you know it worked.** The No-reminders WorkGroup page says how many
Families the newest refresh found in the WorkGroup, and each one's Family
timeline names it. If the name matches no Family WorkGroup in ParishSoft,
the page and System health say so and the refresh logs a warning; the
Families skipped before stay skipped, and no others are, until a refresh
finds the name: fix it in either place.

**What not to do.** Do not make the Family inactive or move it out of the
parish in ParishSoft to stop Reminders: that removes it from the campaign,
its counts and its portal access. Do not use ParishSoft's Send No Mail flag:
it means postal mail. Clearing the setting sends later Reminders to those
Families again. If delivery is paused and resumed around a Reminder, the
resume preview counts the WorkGroup's Families as about to be emailed; they
are still skipped when sent.

## Index

| Situation | Where |
| --- | --- |
| Install, upgrade, roll back | [Deployment runbook](stewardship-deployment-runbook.md) ([scripted](stewardship-deployment-runbook.md#scripted-upgrade)) |
| Update, or an update that failed or stopped, on a server with the updater | [Deployment runbook](stewardship-deployment-runbook.md#on-a-server-with-the-updater) |
| Change a setting in the deployment YAML | [Which can be changed](../development/stewardship-deployment.md#changing-the-yaml-of-an-installed-site), then the [deployment runbook](stewardship-deployment-runbook.md#changing-a-setting-without-an-update) |
| An update says `deployment YAML changed` | [Settings reference](../development/stewardship-deployment.md#changing-the-yaml-of-an-installed-site) |
| The server's disk is full | [Above](#when-the-servers-disk-is-full) |
| An Administrator can't sign in to the Admin portal | [Runtime guide](stewardship-runtime.md#when-no-administrator-can-sign-in) |
| Nightly backup, off-host copy, restore drill, real restore | [Backup runbook](stewardship-backup-runbook.md) ([getting the restore script](stewardship-backup-runbook.md#getting-pk-restore)) |
| A restore: which Families must submit again | [The list of the answers it loses](stewardship-answers-after-backup.md) |
| Check a credential against its provider | [Smoke tools guide](stewardship-smoke-tools.md) |
| Replace a provider credential | [Above](#replacing-a-provider-credential); design in the [credential installer guide](stewardship-credential-installers.md) |
| Replace the Google sign-in client | [Above](#replacing-the-google-sign-in-client) |
| Restart the host while a campaign is open | [Above](#restarting-the-host) |
| Alert routing and windows | [Operational alerts guide](stewardship-operational-alerts.md) |
| Measure the launch send | [Above](#measuring-the-launch-send), with the [mail send report](stewardship-mail-send-report.md) |
| Production activation, Stop go-live and Cancel go-live | [Above](#production-activation); page design in the [Go live page](../specs/stewardship/admin-portal/spec.md#go-live-page) specification; server history in the [go-live readiness](stewardship-go-live-readiness.md), [link preparation](stewardship-production-activation.md), [Production confirmation](stewardship-production-confirmation.md) and [withdrawal](stewardship-production-withdrawal.md) guides |
| Be told from outside that the site or its services stopped | [Above](#outside-monitor) |
| The site is slow or doesn't open because of one visitor | [Above](#one-visitor-overloads-the-site) |
| HTTPS certificate expiry monitoring and renewal failures | [Above](#certificate-expiry) |
| Withdraw published campaign artwork | [Above](#withdrawing-published-campaign-artwork) |
| Keep a Family from getting Reminders | [Above](#keeping-a-family-from-getting-reminders) |
| Take the site down after its campaign | [Taking down a site](stewardship-take-down.md) |
