# Stewardship operational alerts

## Every alert at a glance

For the person who is called. An alert's own words say most of this. The title is
the subject of the email, after the mode and the level. Where the last column says
nothing else, a last message says RESOLVED; a security notice has none. The commands
that show and restart a service are in
[Outside monitor](stewardship-launch-runbooks.md#outside-monitor), step 4.

| Alert | What it means | What to do | How it ends |
| --- | --- | --- | --- |
| Scheduled work is overdue | Something started late: the emails of a send, or other work such as a report | Open Mail queue. If it says that the mail sender is halted, restart nothing: [mail-provider outage](stewardship-launch-runbooks.md#mail-provider-outage). If Remaining doesn't go down within ten minutes and the page names no pause and no sending limit, see that `worker`, `mail-dispatch` and `scheduler` run. System logs says what was late | After five minutes with nothing late |
| Sign-in rate limiter unavailable | Valkey doesn't answer. Family codes and new Admin sign-ins are refused; links in emails and people already signed in go on. Emails may wait, and then go out by themselves | See that `valkey` runs, and read its log. The alert itself goes through Valkey, so it often comes when this is over | At the first check that Valkey answers |
| Sign-in rate limiter state was lost | Valkey was restarted or emptied, usual after an update. Everybody can sign in | Nothing, unless there was no update or restart | After five healthy minutes |
| Sustained Admin sign-in abuse | Many Admin sign-ins failed for three periods of five minutes. The site slows them down | Nothing, unless somebody listed on Users is still refused after fifteen minutes | After five quiet minutes |
| Sustained Family sign-in abuse | The same for Family codes and links | Nothing, unless Families say that their code or link is refused: a refused link counts too | After five quiet minutes |
| Stewardship is not working after an update | An update failed and left the site down. The server sends this, not the site | [On a server with the updater](stewardship-deployment-runbook.md#on-a-server-with-the-updater), at once. Start nothing by hand before that | When the site runs again. No message says so |
| Web server is not responding | Three health checks in a row failed. The site may not open | [Outside monitor](stewardship-launch-runbooks.md#outside-monitor), from step 4 | After five good minutes |
| Email sending failed | The mail service refused, or didn't answer | System health, Mail tile; [mail provider failures](stewardship-launch-runbooks.md#mail-provider-outage). Afterwards Sent mail, Failed: those emails are not sent again by themselves | When the mail service accepts email again |
| Preparing mail after going live failed | Nothing goes out until it is done | Production activation: Retry | When the mail is prepared |
| Email of a send failed before it was sent | At least one email needs a person | Sent mail: Try again now | When none waits for a person |
| A refused email address could not be set aside | Later emails still go to that address | System health, Mail tile | After six quiet hours, without a message |
| Parish data refresh failed | The site goes on with the data it has | [ParishSoft outage](stewardship-launch-runbooks.md#parishsoft-outage), once the emails to Families are sent. While going live, also Go live | With the next good refresh |
| Parish data refresh is overdue | The same: the data gets older | The same | With the next good refresh |
| Unexpected parish data loss | A refresh would have removed too much, and was refused | System health, ParishSoft refresh tile | With the next good refresh |
| Parish data organization mismatch | The key or the settings name another organization | Check with the parish first. System health, ParishSoft refresh tile | With the next good refresh |
| A ParishSoft refresh left fewer Families in the campaign | The Families that are gone get no email and can't sign in | Look in ParishSoft. If it is a mistake, put them back, then Refresh now | When most are back, or after a week, without a message |
| Parish data cleanup keeps failing | Old copies stay, and the database grows | Read the log of `worker` | When the cleanup works |
| A response from a Family was not saved in full | A Family pressed Submit, and the system failed | System health, Version and services tile, at once | When each has submitted, or somebody acknowledged it, or after a day |
| Required backup is overdue | The newest changes are in no backup | Check the backup schedule: [backup runbook](stewardship-backup-runbook.md) | With the next backup |
| Off-site backup copy failed | A recent backup has no copy off the server | Off-site backups (Google Drive): Test access; then the log of the backup run | When the copy is there, a newer backup waits for its copy, or copies are turned off |
| Backup encryption key changed | The last backup was sealed with another key | If nobody planned that, open the newest backup with each kept private key | When somebody confirms it on Backup encryption key, or after two days, without a message |
| Backup refused: no usable backup encryption key | No backup is made | Install the parish's public key again | With the next finished backup |
| The server disk is filling up | A full disk stops the site | Free some space, or enlarge the disk | When there is room again |
| The server clock was set back | It went back by more than five minutes | [The steps below](#the-server-clock-was-set-back) | When the clock has caught up |
| The server could not update Stewardship | An update failed, or can't be installed | Home, last line | When the server no longer reports it |
| The server may have stopped looking for updates | It has not reported for too long | Home, last line | When the server reports again |
| Background task failed | Work behind the scenes; the Family form goes on | Background work, the failed tasks: Retry, or the cause on the task's page | After six quiet hours, without a message |
| Report figures did not verify | Report figures differed when they were counted again. No answers are lost, and the figures are made anew with the next answer or refresh | Nothing, unless it comes again: [fact verification](stewardship-fact-verification.md) | After six quiet hours, without a message |
| System operation requires attention | A critical entry that has no alert of its own | System logs | After six quiet hours, without a message |
| Campaign preparation cleanup failed | Going live stopped before it was confirmed. No invitation email has gone out | Go live: Retry once, or Stop | When the cleanup is done, or going live was stopped |
| An automation session was approved | [What each one is](#automation-incident-kinds) | Read the notices on Automation access | After an hour without another |
| An automation session took an irreversible action | [What each one is](#automation-incident-kinds) | Read the notices on Automation access | After an hour without another |
| An automation session changed user access, integration keys or notification settings | [What each one is](#automation-incident-kinds) | Read the notices on Automation access | After an hour without another |
| An automation session was refused | [What each one is](#automation-incident-kinds) | Read the notices on Automation access | After an hour without another |
| Administrator added to an exact address | [Security notice](stewardship-security-event-mail.md): somebody changed this in the Admin portal | If nobody planned it, undo it. Acknowledge it on Home | It stays on Home until it is acknowledged |
| Hosted-domain rule created | [Security notice](stewardship-security-event-mail.md): somebody changed this in the Admin portal | If nobody planned it, undo it. Acknowledge it on Home | It stays on Home until it is acknowledged |
| Staff added to a hosted-domain rule | [Security notice](stewardship-security-event-mail.md): somebody changed this in the Admin portal | If nobody planned it, undo it. Acknowledge it on Home | It stays on Home until it is acknowledged |
| Backup encryption key replaced | [Security notice](stewardship-security-event-mail.md): somebody changed this in the Admin portal | If nobody planned it, undo it. Acknowledge it on Home | It stays on Home until it is acknowledged |

Nothing raises these yet: “Database unavailable”; “Background worker unavailable”; “Parish data publication is uncertain”; “Campaign purge is inconsistent”; “Campaign purge cleanup failed”.

## Automation incident kinds

The Admin automation interface (ADM-11) adds four closed kinds, each opened
at CRITICAL so the routes send it at once, with fixed text naming no
session, label or Family that points Administrators to the automation
notices on Automation access:

- `automation_approved`: an automation session was approved;
- `automation_irreversible`: a session took an irreversible action
  (Production confirmation, withdrawal or Testing cleanup; observed once
  those commands are released);
- `automation_policy_change`: a session changed user access, integration
  keys or notification settings (observed once those commands are
  released);
- `automation_refused`: an unknown session secret (the first per host per
  hour), a host mismatch, or a command session's key seen by the web.

The web login may observe these four besides the authentication kinds. The
hourly automation maintenance task resolves an episode after an hour without
events, which sends the routes' resolved notice with its own fixed text. See
the [specification](../specs/stewardship/admin-automation/spec.md#notifications).

## The link in each alert

Each alert, by email and in Slack, ends with a line such as
`Open System health: https://stewardship.parish.example/admin/system/health/#health-mail`
([#3766](https://github.com/epiphany40223/parishkit/issues/3766)). The
[specification](../specs/stewardship/background-processing/spec.md#critical-errors-and-notification)
has the rules. For operators:

- `PAGES` in `jobs/operational_content.py` holds each kind's page, which must
  show the problem in the state the site is in when the alert goes out. A new
  kind must be added there, or to `NO_PAGE`; a test fails otherwise.
- The words of an alert must fit that page, and a change of them needs a
  migration that changes the database's copy of them too
  ([rules](../specs/stewardship/background-processing/spec.md#critical-errors-and-notification)).
- The site's address is the deployment's `public_origin`, which every role
  records as `STEWARDSHIP_PUBLIC_ORIGIN`. If it is missing or unusable, the
  alert goes out without the line.
- The copy of the email kept in the database has no link line: SQL compares
  that copy with its own content, which knows no address. The line is added
  each time the message is built for sending, so an alert that was waiting
  during an upgrade has it too.
- Sign-in returns to the page, with its filter, but at its top, not at the
  tile.
- During a restore review alerts still go out, but System health, System logs
  and Background work don't open until the review is released.
- After the release that brings the link, send one real test alert to Slack
  and tap it. Slack's documentation doesn't say whether the link form works
  with `mrkdwn: false`. If it can't be tapped, check that the bare address can
  still be read and copied, and report it on the issue.

## Slack alerts during an outage

Alerts that are raised while the server can't reach Slack wait, for a day at most
([rules](../specs/stewardship/background-processing/spec.md#critical-errors-and-notification)).
Up to about ten minutes after the connection is back the oldest is posted, and the
others follow in order, usually within half a minute of each other. They keep the
times of the problem, so they read late, not new. For operators:

- System logs has an entry for the oldest, `slack_alert` with the reason
  `slack_not_sent`, from its first try. Each look for a connection that hung adds
  `helper_timed_out` for `operational_slack_worker`.
- Background work shows the tasks, "Posting system alerts to Slack", waiting. Many
  turns there are normal.
- If only Slack is blocked, System health says nothing until the oldest alert is a
  day old and has failed.
- A cancelled task is a RESOLVED whose alert never reached Slack. Nothing is
  missing: the email tells of it.

## Alert emails after an outage

Alerts that are raised while no email goes out wait
([rules](../specs/stewardship/background-processing/spec.md#critical-errors-and-notification)).
Once email works again, each Administrator gets the newest one about each problem, not
every repeat. If the problem is over, that is the RESOLVED message, which says what was
wrong and since when. For operators:

- The older ones are cancelled once the newest was delivered. Sent mail shows them as
  "Not sent (cancelled)", and Background work shows their tasks as cancelled.
- If the newest can't be sent, or it is not sure that it arrived, the older ones go out
  after all. So an older alert can arrive after RESOLVED. Go by the times in the emails:
  if "Latest observation" is not later than in RESOLVED, the problem is over.
- An alert can come up to ten minutes after email works again.

## The server clock was set back

This alert comes when the server's clock went back by more than five minutes
([rules](../specs/stewardship/background-processing/spec.md#the-servers-clock-was-set-back)).
Nothing needs restarting. Don't change times in the database.

1. Check the time now, as the backup runbook's
   [Check the host's clock](stewardship-backup-runbook.md#check-the-hosts-clock)
   describes.
2. **The time is wrong:** nobody can sign in to the Admin portal with Google, and
   Google can refuse all email. Correct it at once, also during a send. Turn time
   synchronization on (`sudo timedatectl set-ntp true`), then check again.
3. **The time is wrong, and the server has no time service:** install one if you
   can. Otherwise set the time by hand from a clock you trust
   (`sudo timedatectl set-time 'YYYY-MM-DD HH:MM:SS'`, in the server's own time
   zone), then check again. If somebody is still signed in, pause campaign mail
   first and resume it after. If nobody is, don't wait for that. A time that is
   too early makes the queued work wait longer.
4. **The time is right:** the clock was ahead before, and has been corrected.
   Leave it. Queued work and email start again at the time that System health
   shows. If campaign mail is paused and Resume asks for a test email, the test
   counts only once the clock has passed the time of the pause: send it then. Find
   out why the clock was ahead: often a virtual machine takes its time from its
   host.
5. **The time is right, and the wait is longer than a day:** queued email would go
   out far too late. Pause campaign mail, and open a new issue that says how long
   the wait is. Nothing on the server shortens it.

## Process-log warning categories

Some advice is logged as a WARNING in the process log only, as a failure
category on a reviewed event, and never opens an incident or sends mail:

- `full_refresh_in_lead_window` (on its own `refresh_lead_window_conflict`
  event, BG-12 and #584): a scheduled
  ParishSoft full refresh falls inside the two-hour lead window in which
  the bulk Family send prepares a Production reminder, so its promotion
  would pause that preparation until the Family population is rebuilt.
  The scheduler logs it once per process for each campaign and
  configuration; move the refresh times or the reminder (see the
  [Family mail dispatch guide](stewardship-family-mail-dispatch.md#reminders-prepared-ahead-of-their-due-time)).
- `refresh_catch_up_refused` (on `startup_validated`, #632): the database's
  refresh-tick guard refused the schedule-change catch-up full refresh,
  usually because the configuration changed between the scheduler's
  decision and its insert. Only the catch-up was dropped; scheduled
  refreshes still run. Logged once per scheduler process for each catch-up;
  if it repeats, run **Run a full refresh now** and report it.
- `refresh_decision_refused` (on `startup_validated`, #632): the database
  refused the scheduler's record that a refresh was skipped around a
  Family email or held for a send. Only that record was dropped; the
  scheduler's other refreshes still run, and the slot is decided again in
  the next loop. When a refused skip was for the latest slot of its kind,
  that refresh runs instead of being skipped. Logged once per scheduler process for each slot; if it
  repeats, report it.
- `mail_refusals_not_counted` (on `unstructured_log_suppressed`,
  [#3791](https://github.com/epiphany40223/parishkit/issues/3791)): the
  database doesn't take this release's mail send statistics, so refused
  emails can't be counted and
  [the automatic stop](../specs/stewardship/background-processing/spec.md#when-the-provider-keeps-refusing-the-emails)
  may not work. Each mail sender logs it when it first finds this, and again
  for each refused email, with the mail service's code as
  `mail_refusal_code`. Check that all of the release's migrations were
  applied, and report it if they were; the sender checks again within five
  minutes. During a send, watch Sent mail until then, and pause the campaign's
  emails if many are refused.
- `google_refused_for_clock` (on `mail_provider_failed` for email and
  `task_failed` for an off-site copy,
  [#4066](https://github.com/epiphany40223/parishkit/issues/4066)): Google
  refused the service account's token request because the server's date and time
  are wrong. The key is good: don't replace it. Correct the time (`timedatectl`
  shows it); sending goes on by itself within about 10 minutes, and the next
  backup copies again. If the clock was ahead, emails tried meanwhile, and the
  end of the alert, wait until the corrected clock reaches the times recorded
  then. One line for each email or request refused so. The
  "Email sending failed" and "Off-site backup copy failed" alerts open as for
  any outage. Google refuses the alert's own email too, so until the time is
  right it reaches people only in Slack and on the Admin pages. If the clock went
  back, see [The server clock was set back](#the-server-clock-was-set-back).
- `google_tls_failed` (on `mail_provider_failed`,
  [#4267](https://github.com/epiphany40223/parishkit/issues/4267)): the
  secure connection to Google's token address or mail relay failed, so the email
  was not handed over and stays due. Most often something in the network answers
  in Google's place with its own certificate. The
  [mail-provider outage runbook](stewardship-launch-runbooks.md#mail-provider-outage)
  says how to see which one, and what to do. Sending goes on by itself within
  about 10 minutes once the cause is gone. One line for each email.
- `sign_in_refused_for_clock` (on `unstructured_log_suppressed`,
  [#4066](https://github.com/epiphany40223/parishkit/issues/4066)): an Admin
  sign-in was refused because the server's date and time differ from Google's
  by more than a minute, so nobody can sign in to the Admin portal with Google.
  `error_class` says which way: `jwt.exceptions.ImmatureSignatureError` when
  the server's clock is behind, `jwt.exceptions.ExpiredSignatureError` when it
  is ahead by more than an hour. On the server, `timedatectl` shows the time
  and whether it is synchronized; correct it. Nothing needs restarting. If the
  clock went back, see [The server clock was set back](#the-server-clock-was-set-back).
- `sign_in_failed_at_google` (on `unstructured_log_suppressed`,
  [#4105](https://github.com/epiphany40223/parishkit/issues/4105)): an Admin
  sign-in didn't finish because Google didn't answer the server, or answered
  with a failure of its own. `error_class` names the error's type, such as
  `requests.exceptions.ReadTimeout` for no answer in time; one that ends in
  `GoogleFailed` is an answer. One that ends in `GoogleBusy` means that too many
  sign-ins were already waiting for Google
  ([#4109](https://github.com/epiphany40223/parishkit/issues/4109)); each web
  process logs at most one of these a minute, however many people were turned
  away. A few lines need nothing: the person tries again.
  If they keep coming, check the server's way to `oauth2.googleapis.com` and
  `www.googleapis.com`, and Google's status page. Such tries lock no network
  out.
- `update_runs_limited` (on `unstructured_log_suppressed`,
  [#3214](https://github.com/epiphany40223/parishkit/issues/3214)): the worker
  put ten of the updater's runs into System logs in 24 hours, the most it
  takes, so [later ones wait or are lost](../specs/stewardship/background-processing/spec.md#the-servers-updates).
  No ordinary updater makes so many: look at the server's clock and at the
  update log on the server.
- `server_clock_set_back` (on `unstructured_log_suppressed`,
  [#4141](https://github.com/epiphany40223/parishkit/issues/4141)): the
  worker found the server's clock more than five minutes behind the last task
  that ended. `elapsed_seconds` is by how much. One line for each
  [alert](#the-server-clock-was-set-back).

## How this was built

From here on, this guide is the record of the work.

This increment owns the operational-notification portion of
[BG-10](../tasks/stewardship/background-processing.md#bg-10-critical-notification-and-service-shutdown),
following the [Phase 4 order](../plans/stewardship/overall.md#phase-4-production-scheduling-delivery-and-notifications).
Its source contracts are [critical errors](../specs/stewardship/background-processing/spec.md#critical-errors-and-notification)
and [operational routing](../specs/stewardship/background-processing/spec.md#mode-routing).
The branch starts at verified PR #49 merge `70797cb2`.

## Scope and boundaries

Deliver a coherent path from bounded incident observations through durable
deduplication, escalation/recovery and per-Admin email notification. Reuse the
existing auth incident producer, task/outbox journals,
exact-role service boundaries and isolated provider transports. Do not create
a parallel authentication detector or a caller-controlled operational exemption.

Operational notifications bypass campaign Testing rerouting, not authorization
or durable delivery evidence. Current exact Admin recipients must be rechecked;
Staff and Ministry leaders do not become operational recipients by implication.
Fixed content identifies deployment mode and excludes Family/Member information,
credentials, free-text submissions and access links. Email delivery failure must
not recursively allocate email-failure notifications. Unknown external outcomes
must not become automatic resends.

Audit existing stop-event, bounded-drain, lease and recovery behavior before
adding shutdown mechanisms or marking BG-10.04/.05 complete. Later publication,
backup, restore and purge producers remain with their owning phases; defining
a closed incident kind does not enable those workflows. No historical upgrade
compatibility or retained-development-database changes belong here.

At the email-dispatch checkpoint, the increment is split at its independently
testable incident-to-email boundary to keep review cost bounded. Optional Slack
has a closed transport and current-channel reader here, but no runtime submission
owner. The next increment must complete Slack outcome ownership, remaining
current-phase health producers and notification/shutdown acceptance before
advancing to ADM-05 or Gate 3. This is a delivery boundary, not removal of any
BG-10 acceptance criterion; all BG-10 task checkboxes remain open.

Gate 3 has not passed. Use fake/disposable transports only; no real provider
delivery, deployment or release is authorized by this increment.

## Checkpoints

1. Define the closed incident taxonomy and typed, fixed-content alert compiler.
2. Implement durable incident/occurrence ownership, suppression/escalation and
   recovery with strict SQL admission and fresh-install schema evidence.
3. Bind current Admin recipients, scheduled preparation and
   independently authorized delivery with explicit outcome/retry handling.
4. Integrate existing critical-log/auth producers and email delivery fault tests;
   retain the explicitly deferred Slack/health/shutdown handoff above.
5. Finish at least three dual-source review/fix rounds and exact-head CI, then
   deliver through the protected auto-merge cycle.

## Execution evidence

The first checkpoint provides a closed incident taxonomy, validated non-personal
facts and fixed subject/HTML/plaintext alternatives. Mode and recovery are
explicit, counts use USA grouping, and timestamps are labelled UTC. UTC timezone
objects returned by database adapters normalize without changing presentation.
(Since [#967](https://github.com/epiphany40223/parishkit/issues/967) the
timestamps show parish local time with the zone named instead.)
Byte-exact alert matching relies on the app image's and the PostgreSQL image's
time zone data agreeing for the parish zone.
At this checkpoint the compiler was not yet connected to a dispatch owner;
the subsequent email-dispatch checkpoint below supplies that boundary.

All 42 focused compiler checks pass in 0.06 seconds; Ruff check/format pass.
No database schema or grants have changed at this checkpoint. Durable storage,
recipient selection, routing, transports and producer/shutdown integration are
not yet complete. No BG-10 task or gate is marked complete by these unit tests.

The pure transition checkpoint adds bounded repeat suppression, immediate
severity escalation, sustained-warning escalation and one recovery notice for
previously notified incidents. Resolved history is never reopened; a recurrence
starts a new episode. Counters saturate without stopping notification work.
Owning producers must resolve healthy conditions: elapsed time alone does not
prove a warning continued through an unobserved interval. (Since
[#3766](https://github.com/epiphany40223/parishkit/issues/3766), kinds that
nothing can prove over
[end by six quiet hours](../specs/stewardship/background-processing/spec.md#how-an-incident-ends).)
The durable owner must
supply database time, serialize the episode and persist the transition together
with its notification occurrence; these functions grant no delivery authority.

The compiler and transition checks together pass 74 tests in 0.26 seconds without
database startup. Policy defaults are 900 seconds for repeat suppression and
sustained-warning escalation, bounded to 60–86,400 seconds; configuration wiring
remains in progress. Database ownership and provider integration remain open.

## Durable episode checkpoint

The fresh-install baseline now includes operational episodes and immutable notice
occurrences. One active episode per closed incident kind is serialized across
processes. SQL computes counts, severity, observation time and resolution, and
creates each notice in the same transaction. Notice failure rolls back the
episode change. Recovery never reopens history; the next failure starts a new
episode. The general worker may submit bounded observations but cannot edit
derived state, rewrite pinned policy, insert notices or delete history. Other
runtime identities receive no incident mutation grant.

The application entry point has no caller-clock parameter. Controlled fixture
insertion can represent an earlier finite observation for timing tests; ordinary
observation/recovery uses the database statement clock. The producer still owns
exactly-once consumption of its input; replaying a source event must not inflate
occurrence counts. Producer integration remains unfinished.

An independent fresh installation of predecessor `70797cb2` matched its retained
fingerprint. Comparison with the new baseline found only the two owned tables:
28 columns, 42 constraints, seven indexes, five functions and five triggers were
added. No existing object changed or disappeared, and row policies are unchanged.
Model-contract validation found literal-cast and expression-grouping differences
in five new constraints; these were corrected to the model-compiled definitions
before the final fingerprint was accepted. Retained development databases were
not upgraded, reset or deleted.

Validation passes 68 PostgreSQL checks in 20.18 seconds, including incident
behavior, the actual worker/denied-role grants, concurrent absent-row creation,
atomic rollback, full fresh catalog/model equivalence and immutable/version
guards. The configuration/compiler/policy suite passes 189 checks in 0.35 seconds.
No delivery consumer or provider authority is enabled by this checkpoint.

## Operational policy configuration

These technical settings live in deployment YAML, not campaign templates:

```yaml
deployment:
  operational_alerts:
    suppression_seconds: 900
    escalation_seconds: 900
    source_stale_seconds: 1800
```

`suppression_seconds` is the gap before an open incident's first repeat
notice; later repeats back off to at most one a day, as
[Critical errors and notification](../specs/stewardship/background-processing/spec.md#critical-errors-and-notification)
describes. A few kinds repeat once a day whatever this says, such as those about
[mail that waits for a person](../specs/stewardship/background-processing/spec.md#mail-that-waits-for-a-person).
The six quiet hours after which
[some incidents end](../specs/stewardship/background-processing/spec.md#how-an-incident-ends)
are fixed.

Each window is bounded to 60–86,400 seconds. Services read the policy from
their rendered configuration, which provisioning writes from the deployment
YAML, so set it before provisioning, and don't change it later: every update
is then refused until the old values are back
([Changing the YAML](../development/stewardship-deployment.md#changing-the-yaml-of-an-installed-site)).
Environment/explicit deployment
overrides use `PARISHKIT_STEWARDSHIP_OPERATIONAL_SUPPRESSION_SECONDS`,
`PARISHKIT_STEWARDSHIP_OPERATIONAL_ESCALATION_SECONDS` and
`PARISHKIT_STEWARDSHIP_OPERATIONAL_SOURCE_STALE_SECONDS`, with the existing
explicit-over-environment-over-YAML precedence. They act only where the
deployment YAML is loaded: an override in the operator's shell during
provisioning is written into every rendered configuration, and the same
override must be present when `retarget-image` runs, or the recorded and
current inputs differ and it refuses. Running services never see these
variables. Services read the policy at startup. The producer pins that
policy when opening an episode, so a new policy affects new episodes, not
recorded decisions or an already-active episode. Web/operator startup now wires the validated policy for
the incident producers. The source freshness threshold instead applies at each
sample; changing it cannot resolve an existing incident without a new successful
source observation. Since #510, `source_stale_seconds` means how late a
scheduled full refresh may be before `source_stale` sounds, not how old the
newest snapshot of any kind may be (see
[ParishSoft data age and connection](../specs/stewardship/operations/spec.md#parishsoft-data-age-and-connection)). See [source health](stewardship-source-health.md) for initial
grace and full-refresh recovery evidence. These settings never authorize recipients
or external I/O.

## Private transport checkpoint

Operational mail and Slack now have separate closed private-pipe schemas. Both
accept only typed incident facts and rebuild fixed content inside their isolated
helper. They have no body/template/attachment/access-link input (since #3766
they carry the site's address, for [the link](#the-link-in-each-alert)). Each email has
exactly one recipient; Slack disables markup and previews. Existing SMTP
acceptance/uncertainty and bounded Slack POST behavior are reused without
widening the Family, digest or fictional readiness payload types. Provider
uncertainty remains unknown, not an automatic retry decision. A Slack helper
reports before its request, as a mail helper does before `DATA`
(`data_report`, #4274).

The new transports plus existing Slack/weekly regressions pass 129 checks in
1.55 seconds, including synthetic real-helper invocation with invalid credentials
that cannot contact providers. Durable recipient selection, submission admission,
outcome reconciliation and producer/runtime integration are still unfinished.

Draft PR #50 runs full CI alongside implementation. Its first checkpoint exposed
the new SQL file missing from both explicit Docker build-context allowlists;
both were corrected without broadening the context. All 41 focused build-contract
checks pass in 0.21 seconds. That failed CI run is not acceptance evidence; the
corrected head must pass CI before this draft can be delivered.

## Critical producer intake checkpoint

The maintained general worker now consumes bounded pages of immutable CRITICAL
logs, including events created directly by SQL safeguards. Exact log receipts
commit with incident observations and notices under the live Task fence. There
is no timestamp watermark: late commits with older timestamps remain eligible.
Failure rolls back the whole page without losing its independently durable
source logs. Scheduler production is independent of campaign/configuration
holds and grants no provider authority.

Authentication incidents use their existing distributed detector and window
deduplication. Critical observations and limiter recovery atomically create the
same durable notice intents; isolated warning windows do not fabricate sustained
abuse. The web role receives only bounded incident-observation authority, not
notice writes or provider credentials. Deployment policy is wired at startup.
The obsolete unreleased `notification_pending` placeholder is removed in favor
of actual notice records. No retained database was altered or deleted.

Independent catalog comparison against `70797cb2` found the three owned tables
and their guards, plus only the intended removal of that placeholder column and
its NOT NULL constraint. Existing objects and row policies otherwise match.
All 60 focused PostgreSQL checks pass in 34.67 seconds with one shared fresh
database setup. Runtime, configuration and transport regressions pass 429 checks
in 1.64 seconds; Ruff check/format pass. Actual recipient fanout, submission and
outcome recovery are still unfinished, and no BG-10 checkbox is complete.

Current recipient/content selection also passes three restricted-role PostgreSQL
checks in 11.19 seconds, without a campaign or live providers. These verify exact
Admin grants, Staff/Ministry/domain exclusion, Testing and restore exemptions,
revocation, optional independent Slack routing and file/SQL coherence. The mail
role can read the non-personal incident/notice facts, not mutate them. These
readers are not send permits: durable fanout and submission admission remain open.

## Durable recipient preparation checkpoint

Each notice now receives one immutable exact-Admin cohort and bounded pages of
individual outbox intents. Cohort capture, each child Task/render and its recipient
receipt are guarded by the real preparation claim and commit atomically. Restart
reuses retained recipient identities. Initial setup without routing leaves notices
pending rather than consuming a retry budget. Preparation does not call providers
or claim that an email was delivered.

SQL independently compares fixed operational content, exact recipients, captured
configuration and mode. An injected body or missing recipient receipt rolls back
the page. Contract checks compare every closed kind and recovery content with the
application compiler using one shared database setup. Dispatch will replace the
captured-mode rendering with current-mode content under current Admin authority;
the outbox's allocation-mode identity itself remains historical and immutable.

All 40 focused PostgreSQL checks pass in 43.77 seconds, including existing Family
mail preparation and complete fresh catalog/model agreement. Runtime and grant
regressions pass 247 checks in 1.04 seconds. The independent fresh baseline audit
contains five new operational tables and owned helpers; the only existing
function change admits the new exact preparation owner. The prior auth-placeholder
removal remains the only removed column/constraint; row policies are unchanged.
Model equivalence caught and corrected a literal-cast difference in the new mode
constraint before accepting the fingerprint. No development database was changed.

Provider submission, Slack outcome ownership, remaining health producers and
shutdown acceptance are still open. The draft is not ready for final reviews or
merge, and BG-10/Gate 3 remain incomplete.

## Operational email dispatch checkpoint

The shared outbox Task now selects independently admitted campaign and operational
owners from stored identity. Operational MAIL rechecks the complete cohort,
current exact Admin, coherent configuration and installed Workspace fingerprint;
it commits an attempt before using the closed private helper. Current-mode fixed
content is enforced independently in SQL. Provider outcomes and abandoned-attempt
uncertainty use the existing numbered outbox journal; no unknown result permits
automatic resend. In-flight observations remain valid after mode/grant changes.

Definitive failures and exhausted preparation create fixed ERROR logs from their
immutable evidence, not recursive CRITICAL email events. This uses guarded SQL
triggers rather than granting MAIL arbitrary log insertion. A focused systemic-
failure test caught that permission distinction before this checkpoint committed.
The triggers return before delivery lookups for unrelated progress/heartbeat work.

The operational plus existing Family dispatch suite passes 23 PostgreSQL checks
in 56.67 seconds. The expanded operational/schema suite passes 24 in 28.66 seconds;
the final logging-trigger optimization and fresh fingerprint pass three targeted
checks in 12.62 seconds. Runtime/private-transport regressions pass 277 checks in
1.35 seconds. The independent fresh audit adds only operational helpers/triggers
and the reviewed owner/result dispatch branches; no existing table or row policy
changed at this checkpoint. Slack outcome ownership, other producer integration,
shutdown acceptance, three dual-source review rounds and final CI remain open.

## Focused test timing checkpoint

CI run `35298891939` measured 105.47 seconds for the final-setup installer
contention case and 51.48 seconds for cancellation between provider pages.
These tests use synthetic provider exchanges but were waiting for production
request, safety and retry budgets. Their shared setup helper now supplies a
short actual request timeout, one-second additional safety margin and retry
delay. The unchanged transport still reserves its full five-second forced drain;
real database time, advisory locks, lease deadlines and admission checks remain.
Production defaults and transport contract tests are unaffected.

All 16 focused final-setup tests pass in 135.07 seconds with one database
bootstrap. The two cases above take 18.90 and 9.23 seconds locally. These local
and CI measurements are not a controlled machine-to-machine benchmark; the
next full CI run must establish the resulting shard improvement.

CI run `35300838349` subsequently passed all checks on `c9fd22f`. Its corresponding
two test calls took 19.12 and 8.33 seconds, and shard 6 test time fell from 716.11
to 553.91 seconds. The slowest PostgreSQL job still took 18m06s, so this is a
measured targeted improvement, not completion of the overall CI-speed work.

## Review round 1 correction record

Dual-source review `20260917-225013-916ecb` reviewed `70797cb2..c9fd22f`, with
three Claude shards and one Pika-owned Codex reviewer. Both sources completed
without degradation. Raw severities were two HIGH, seven MEDIUM and 16 LOW;
Pika produced eight validated entries by merging two distinct issues at one
location. Corrections treat those as distinct findings rather than losing either.
Corrections pass all 60 focused PostgreSQL checks in 44.20 seconds and 228
runtime/circuit regressions in 0.99 seconds. Ruff and Markdown lint pass. A fresh
independent catalog comparison against the previous checkpoint changes only the
incident state, operational dispatch and delivery-error function bodies; every
other catalog object is identical. The checked-in fingerprint and full model
contract pass. This completes round 1; round 2 reviews the correction delta.

- Accepted HIGH: operational provider trip held new work forever. The operational
  consumer now opts into a five-minute cooldown; campaign circuit behavior and
  in-flight drainage are unchanged. Tests cover systemic and repeated temporary
  outages followed by recovery.
- Accepted MEDIUM within the merged entry: terminal incomplete fanout stranded
  children. Exact unsent children now cancel with `preparation_failed`, with SQL
  independently proving the latest parent's terminal state and incomplete cohort.
  Parent exhaustion and child cancellation create fixed ERROR records, not alerts.
- Accepted HIGH: enqueue/claim during authority mismatch exhausted preparation.
  Production now waits for coherence; hint/claim repeat that check, and a later
  capture race records a held retry excluded from the failure budget.
- Accepted MEDIUM: page capture needlessly reselected routing. Existing cohorts
  now retain their captured recipients without reading new routing; compiled
  admission still verifies coherence before executing a page.
- Accepted MEDIUM: absent email settings could exhaust a live intent. Channel
  absence holds claims; loss after claim uses the existing held-retry journal.
  Tests remove and restore the actual configured channel without spending attempts.
- Accepted MEDIUM: web could write worker-owned incident kinds. SQL now restricts
  that identity to the four authentication kinds on both INSERT and UPDATE.
- Partly accepted MEDIUM: intake needs routable Admins. The metadata predicate
  now checks exact Admin existence and capture races become holds. Domain-wide
  Admins and email records missing mandatory sender/reply-to are already rejected
  by policy/configuration validation; no invalid-configuration fallback is added.
- Rejected MEDIUM (false positive): unknown log events poisoning the collector.
  `schema/tables.sql` already has `operational_event_safe`, whose closed values
  match `Event`; an attempted unknown SQL insert fails before collection. No
  obsolete-schema/enum-rename compatibility is required in this fresh baseline.
- Deferred MEDIUM to the explicitly scoped next health-producer increment:
  healthy-window resolution for `admin_abuse`, `family_abuse` and
  `limiter_state_lost`, plus repeated observations for sustained limiter outage.
  Only `limiter_unavailable` currently supplies an observed recovery signal.
  Elapsed silence must not manufacture recovery. Complete these before BG-10
  or Gate 3, alongside the deferred Slack/shutdown acceptance.
- Fixed LOW: pin only the collection test's scheduler-minute bucket so a minute
  rollover cannot spuriously fail idempotence. Real database/incident clocks stay
  unchanged. Other LOW suggestions remain non-blocking; provider uncertainty
  already creates the shared durable WARNING, invoker-only helper ACLs follow
  existing ownership conventions, and full producer-volume tuning belongs to
  the later performance acceptance. No HIGH/MEDIUM issue is silently downgraded.

## Review round 2 correction record

Dual-source review `20260917-231657-031dfd` reviewed `c9fd22f..8c62ad2` with
one Claude and one Pika-owned Codex reviewer. Both completed without degradation.
Raw severities were zero HIGH, two MEDIUM and six LOW; both MEDIUM entries
validated. The dispositions below preserve the bounded provider policy rather
than replacing admission with an effectful half-open reservation.

- Fixed MEDIUM: authority mismatch escaped fanout hint admission as `ConfigError`
  and aborted the scheduler's entire mixed page. Hint/claim now return a held
  admission result, while effect-time races still become journaled held retries.
  A real-role mixed scheduler test proves the collector's hint is published and
  the held preparation consumes no attempt.
- Rejected MEDIUM (false positive): the claim that a cooldown admits every queued
  alert simultaneously and exhausts them after ten minutes does not match the
  maintained solo, concurrency-one consumer. Each subsequent send rechecks the
  shared circuit; denied hints consume neither Task nor provider attempts. Actual
  provider attempts remain bounded, and definitive systemic nonacceptance remains
  a durable terminal failure with an ERROR record, as designed. New PostgreSQL
  tests cover both systemic and repeated temporary outages, seven denied hints
  with zero attempts, and successful later delivery after a simulated hour.
  Only the process cooldown clock and external SMTP are replaced; SQL clocks,
  live role admission, Task execution and durable outcomes are real.
- Fixed LOW: combine repeated cohort and parent-state reads into one metadata
  query, retaining the separate mandatory lock-order proof. The real-role test
  asserts the resulting two-query budget.
- Fixed LOW: cover channel removal after an existing MAIL claim as well as before
  claim. The maintained execution journals a held retry without consuming a
  preparation or provider attempt; restoring the channel admits waiting work.
- Clarified LOW: Gate 3 has not passed. Slack runtime ownership, remaining health
  producers and shutdown acceptance still have their explicit next-increment
  owner. Invalid/missing routing remains a hold; elapsed silence is not recovery.

Post-fix validation passes all 21 focused PostgreSQL tests in 32.10 seconds,
228 runtime/circuit checks in 1.10 seconds, Ruff and Markdown lint. No SQL catalog
object changed in this round. Full CI run `35302605738` passed all 24 checks plus
DCO on the prior head `8c62ad2`; the correction head requires its own CI. Round 2
is complete; round 3 reviews its correction delta with surrounding context.

## Review round 3 and delivery handoff

Dual-source review `20260917-233552-6256a7` reviewed `8c62ad2..547d2a9` with
one Claude and one Pika-owned Codex reviewer. Both completed without degradation;
raw severities were zero HIGH, zero MEDIUM and two LOW. Finalization approved
with no validated Medium-or-higher findings. Codex's read-only review could not
run pytest because its sandbox had no writable temporary directory; the parent
ran the focused tests recorded above, and full CI remains independently required.

The LOW request for denied-claim coverage is already handled by the neighboring
seven-denied-claims regression; the mixed-scheduler test independently proves the
collector hint survives. Keep both contracts without repeating fixture setup.
The low-confidence raw-SQL table-name suggestion is non-blocking: this repository
uses fixed SQL identifiers for the fresh baseline, with real-role/schema tests
checking the matching model/table/grant contract. No accepted finding remains.

All three review/fix rounds are complete. The final history is consolidated into
eight adjacent logical groups, preserving the final tree exactly; signed-off
history and exact-head CI/DCO must pass before protected merge. The PR records
the final tested SHA, CI and merge receipt; its successor records the verified
main merge. Full BG-10 remains incomplete for the explicitly named Slack,
health-producer and shutdown scope above. No live provider, deployment, release
or Gate 3 approval is implied.

## Protected delivery

[PR #50](https://github.com/epiphany40223/parishkit/pull/50) auto-merged as
`18959490893f60f25648bf580a56b210fdeec999`, verified on refreshed `origin/main`.
Final head `c12d5dc5232db21834b1a5b8c317366a2e2d55d1` passed all 24 CI jobs in
run `35304228883` and DCO. No merge queue or protection bypass was used. The
eight logical signed-off commits retain the exact pre-squash tree. This receipt
supersedes earlier pending-review/CI/merge notes, not the remaining BG-10 scope.

PostgreSQL shard 1 remained the slowest at 18m34s, followed by the 45-second
coverage aggregation. The baseline runs only on shard 1; schema bootstrap is
once per shard. Continue measured fixture/cost improvements without removing
application behavior or permission coverage. The
[remaining operational health increment](stewardship-operational-health.md)
starts from this verified merge; Gate 3 has not passed.
