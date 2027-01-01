# Stewardship background processing

All external calls, scheduled mail, large exports, publication, cleanup, backup,
and source refreshes execute outside web request processes. Interactive actions
create durable work and return a status link. The web application remains
responsive while workers run.

## Durable scheduling and task execution

PostgreSQL stores schedule definitions, occurrence records, task runs, and
outbox rows. Exactly one scheduler service scans due definitions at least once
per minute and inserts occurrences with unique idempotency keys. Celery/Valkey
delivers execution hints; workers always claim/check the PostgreSQL record
before acting.

Each scheduler scan also recovers lost broker hints from PostgreSQL: in bounded
batches it re-emits hints for due, unclaimed pending/retryable TaskRun,
occurrence, and outbox work, subject to its retry time, admission gates, and
owning service queue. Hint publication is retryable even when the durable row
already exists. Valid leases exclude duplicate claims; expired leases follow
the ordinary recovery policy. Provider-submitting or delivery-unknown mail
goes only to reconciliation, never automatic redispatch. Holds remain enforced.
Broker loss may delay work but cannot strand it because its original insertion
hint was lost; duplicate hints still refer to the same idempotent durable row.
A consumer first reads the hinted row without the work-order lock and drops
the hint unless the task is claimable (queued or retry-waiting, and due) or,
for recovery, abandoned or past its lease. Only then does it take the
handler's locks and repeat that check authoritatively. A row that becomes
actionable after the first read is due work that a later scan hints again.

A scan does not re-admit a TaskRun it published a hint for in the last 45
seconds while the row's version is unchanged, since that hint is still queued
or was just taken (#394). Any transition bumps the version and ends the skip,
and a lost hint is replaced once the 45 seconds pass, before the broker's
60-second hint expiry. The due-work health
sample still counts a skipped row as admitted, so overdue work is still
reported late. A skip does not recheck admission, so for up to 45 seconds after
a pause, close or mode change a row hinted just before it still counts as
admitted rather than held; nothing is published for it, and recovery needs
five minutes of clear scans in any case. Likewise, a hint refused during a
short pause leaves its row unchanged, so after the resume the row waits until
45 seconds after that hint was published. This memory lives only in the scheduler process: a restarted
scheduler admits and hints every due row again. The
[bulk Family send](#bulk-family-send)'s consumers find their own due rows,
so a scan admits at most two of its rows per task type and page (one
wakeup per consumer process) and skips the rest the same way. The exception
is Family delivery under the per-message transport fallback, which the
scheduler reads like the mail consumers do: those consumers do not drain,
so every due delivery row is hinted, as for any other task.

The scheduler holds a session advisory lock on its one database connection
so that only one scheduler runs. Before and after each producer and scan
step it checks that it still owns that lock: the same thread, the same open
connection, the check still inside its own session scope, and the lock
itself as listed in `pg_locks`. The three local checks run on every step.
Reading `pg_locks` briefly takes every lock-manager partition, so a passed
server check stands for one second; it is still made at the start of every
loop (#629). Within that second a session the server ended
(`pg_terminate_backend`, `idle_session_timeout`, a dropped network) looks
open until its next statement fails, so one check can pass. That is safe:
any database work on the dead session fails at its next statement, the SQL
guards that need scheduler ownership check its lock in the caller's own
session, and the only exposure is a duplicate hint, which a consumer's
claim ignores under the task's row lock.

Until a new site's setup is finished, only its bootstrap configuration is
active: there is no parish, time zone or ParishSoft integration, so the
scheduler plans no ParishSoft refresh
([#3826](https://github.com/epiphany40223/parishkit/issues/3826)). Its other
producers run and find nothing of a campaign. This is no failure: the scheduler
logs one INFO `startup_waiting` line (reason `initial_setup`) at its first such
loop and one INFO `startup_wait_ended` line (reason `setup_completed`) at the
first loop with the parish's configuration, and nothing of it in between. A
restart while setup is unfinished logs the first line again. Everything else
stays an ERROR in this time too: a configuration that is missing or unreadable,
or on which the files and the database disagree other than while setup applies
its own, and a database that does not answer.

Each scheduler loop, every two seconds, runs about twenty producers. A
producer first asks "is there anything to do?" with plain reads that take no
lock, and joins the global work-order lock only when the answer is yes
(#715). Each such read covers every condition its locked pass acts on: it
is the locked pass's own decision (the same query, or the same shared
predicate) or a wider one, never a narrower one, so a skipped pass would
have written nothing. The runtime singletons it needs (the system
configuration row, the current campaign with its configuration, the
campaign's credential row, its work gate and catch-up state) are read at
most once per loop, without locks, and only when a producer asks; the clock
is read afresh by every producer, so work that falls due (a reminder, a
boundary, a refresh slot, a report email send) starts on the loop it falls due, as
before. These reads are hints only. A producer that finds work reads
everything again under the lock with its usual row locks and admission
checks, and the SQL guards, pause and withdrawal checks included, stay
authoritative. A change another session commits after a loop's read (a
configuration change, a pause, new work) is seen by the next loop, the same
bound as a change committed just after a locked read. When no scan is part
way through the due rows, a loop first publishes the hints for at most 20 of
them before its producers run, then a full page after them, so newly due work
is not held up behind slow producers (#394); the second scan continues from
where the first stopped. These two scans page the due rows oldest first, and a
due row the scheduler refuses (a paused send's messages, a held task) stays due
and is checked again on every pass, so with a few hundred of them a pass takes
several loops. So that a newly requested task (a refresh, a load, an export)
does not wait for the pass to reach it, every loop starts, before anything
else, with a newest-due scan (#1921): at most 10 queued or retry-waiting rows
that fell due since the previous loop's newest-due scan, with a minute's
overlap for a request that committed late, newest first. It admits and
publishes them exactly as the other scans do, one locked transaction per row,
and passes over rows an earlier newest-due scan already looked at while they
are inside that window and unchanged (a row that failed and is retrying is
looked at again). The window never reaches back more than five minutes beyond
the overlap, however long scans have been failing. It moves no cursor and adds nothing to the due-work
health sample, so the oldest-first pass still reaches every due row in order.
No row is checked twice in a loop: the later scans skip a row the newest-due
scan checked whose version has not changed, as they skip a row published in
the last 45 seconds, and the next loop's newest-due scan checks a row skipped
this way again, so a hold that clears during a loop delays it one loop while
the row is still inside the newest-due window, and otherwise until the
oldest-first pass reaches it, as before. A hint for a delivery task goes first
in its bulk send batch, so sends are not strictly oldest-first across
Families; the order within one Family is enforced in SQL. How
many hints it published goes only to the debug log. A loop in which any step
failed waits twice as long
as the last one, up to 60 seconds, and a clean loop returns to two seconds.
Export cleanup lists
the attempts no cleanup task owns yet with a plain indexed query and
evaluates the export admission functions only for those.

Ordinary Production campaign occurrences are created and claimed only when
global mode is Production and lifecycle/date/admission predicates permit them.
Testing rehearsal work is separately and immutably classified, never satisfies
a Production occurrence, and ordinary rehearsal work runs only for the current
`draft` campaign during its resolved campaign-local interval. Explicit Admin
page/email previews and the readiness test-recipient send are permitted outside
that interval, and chosen-Family tests and a Testing response's receipt before
it; none of them creates or satisfies a live schedule occurrence.

An occurrence key identifies revision-specific work, for example
`mail:<campaign>:<schedule-uuid>:<revision>:<target>:<slot>:<mode>`. The stable
schedule fulfillment defined by the
[data model](../data/spec.md#schedule-revisions-and-fulfillment) prevents a new
revision, scheduler restart, or manual retry from creating a second successful
semantic delivery.

The following tables are the authoritative state/transition contract for
TaskRun and ScheduleOccurrence. Transitions not listed are rejected; an
idempotent repeated operation may return the existing state without adding a
second transition. Each transition records actor/worker, time, reason, attempt,
and expected row version/lease fencing. Domain-specific admission and safe-point
rules can restrict a listed transition, never bypass them.

SQL also binds every TaskRun write to the database login, because the worker
identity in a transition is supplied by its caller. Only the login whose
service executes a task type (the worker for the general queue, mail dispatch
for the mail queue) may claim or transition it. Web only creates tasks and
cancels an Admin's waiting cleanup task. The scheduler only cancels superseded
waiting source work. A login may create a task type, as a new task or an
explicit retry, only if its own code creates that type.
`stewardship_task_type_creators_v1` lists those logins for each type:

- Web, including the Admin command line, creates the types for Admin and Family
  requests and Admin retries.
- The scheduler creates the types its producers queue.
- Web also creates the final setup load, which the scheduler queues, but
  only as Finishing setup's Load again: a retry of the load's newest failed
  run that SQL admits for the setup's own live Administrator alone
  ([a final load that fails](../admin-portal/spec.md#a-final-load-that-fails)).
- Web creates a campaign's start or close, which the scheduler queues, only as
  the [retry of a failed one](#retrying-a-failed-start-or-close): SQL admits
  only the next run after the chain's failed one.
- The worker creates two types: delivery messages its preparation and fan-out
  handlers build, and the full source refresh that replaces a retired quick
  update (see [quick updates removed](#quick-updates-removed)).
- Mail dispatch creates no tasks.

Every type that some service executes has at least one creator, except
`family_address_retry`: no login may create one, and only a SECURITY DEFINER
function (`stewardship_address_retry_open_v1`) does.
`tests/stewardship/test_task_creators.py` pins each creating call site to its
types and login. SECURITY DEFINER commands, such as the delivery recovery
commands and the Production confirmation's catch-up insert, run as the schema
owner and are exempt from this binding.

| TaskRun state | Terminal? | Permitted next states and conditions |
| --- | --- | --- |
| `queued` | No | `running` on authorized claim; `cancelled` before execution |
| `running` | No | `succeeded` on verified task completion; `retry_wait` on safely retryable failure; `failed` on permanent failure or exhausted retries; `cancelled` at a verified safe point; `abandoned` after loss of the owning lease |
| `retry_wait` | No | `running` on authorized claim after retry time; `cancelled` at a safe point |
| `abandoned` | No | `retry_wait` after fenced recovery proves retry safe; `succeeded` after verified completion; `failed` after verified permanent failure/exhaustion; `cancelled` after proof of safe cancellation |
| `succeeded` | Yes | None |
| `failed` | Yes | None; explicit retry creates a linked new TaskRun |
| `cancelled` | Yes | None; later independently authorized work is a new operation |

Workers heartbeat and record phases/progress; the heartbeat and progress
events of a run that finished more than 30 days ago are pruned by the
[maintenance task](../admin-automation/spec.md#maintenance-task), the
general worker's hourly housekeeping, which also deletes ended Admin and
Family sessions and expired anonymous sessions. A worker's
lease renewal runs
every 20 seconds on its own connection and confirms a 60-second lease. A
renewal stopped by its own lock or statement limit has not lost the lease:
it is logged and tried again every 2 seconds while the last confirmed lease
(timed from before the claim's or that renewal's transaction began) still
has 20 seconds in hand. The margin plans retries but is not a hard bound,
since a renewal may wait for the handler's lock before its statements; the
hard bound is local: once monotonic time passes the confirmed lease's end,
the run refuses to start any new unit of work, whatever the renewal is
doing. Once the margin is gone, new work is refused first and then the run
stops
([#386](https://github.com/epiphany40223/parishkit/issues/386)). Any other
failed renewal, a lost claim included, stops the run at once. This narrows
the phase-2 consolidation review's C36 decision, which rejected a second
renewal attempt on any uncertainty: the retry covers only the renewal's own
bounded waits, it is decided from local time measured before the lease was
committed, never from a deadline read back, and the database still refuses
to renew an expired claim, so a retry can end a run but never extend one
past its lease.

Recovery of `abandoned` work requires lease expiry, fencing of the former
owner, and task-specific external-request deadlines/reconciliation. Lease expiry alone never proves that an
external write failed or was cancelled. An unresolved effect must remain
durably represented as blocking work; a task performing only a reconciliation
handoff may complete once that handoff is durable, but the underlying uncertain
occurrence/outbox still blocks quiescence. Cancellation never claims to undo
committed effects or discards resumable domain checkpoints.

Automatic retries and safe abandoned-claim recovery reuse the nonterminal
TaskRun, appending attempt history and advancing fencing. An explicit permitted
retry of a terminal `failed` task creates a new linked TaskRun under the same
logical operation and unchanged domain request/checkpoints. Lock the retry
chain to allocate a monotonically increasing retry sequence and allow at most
one nonterminal run in that chain. A repeated retry command returns the same
allocated run; its derived execution key does not change the stable semantic
delivery/operation key. Original failed runs remain terminal. Recheck current
authorization, configuration, schedule revision, domain applicability, and all
admission gates before retry; a retry button is not a new-work exemption.

| ScheduleOccurrence outcome | Terminal? | Permitted next outcomes and conditions |
| --- | --- | --- |
| `pending` | No | `running` on authorized claim; `skipped` when safely inapplicable/cancelled; `coalesced` when atomically assigned a replacement |
| `running` | No | `pending` for safe retry or durable waiting work; `delivery_unknown` for unresolved provider acceptance; `succeeded` on verified completion; `failed` on definitive failure/exhaustion; `skipped` or `coalesced` only at a verified safe point |
| `delivery_unknown` | No | `succeeded` on evidence of acceptance; `pending` for a safe retry or explicitly authorized resend; `failed` only after definitive non-acceptance and permanent failure/exhaustion |
| `succeeded` | Yes | None |
| `skipped` | Yes | None |
| `coalesced` | Yes | None |
| `failed` | Yes for automatic scheduling | `pending` only through an explicit authorized retry of still-applicable work |

Occurrence retry preserves the same unique occurrence/semantic identity and
appends immutable attempt/transition history rather than reinserting the row
or erasing failure evidence. A failed-occurrence retry and its new TaskRun are
created atomically under the occurrence/fulfillment/retry-chain locks. Repeated
commands cannot create parallel attempts or bypass an already fulfilled slot.
Outbox retry preserves its one-row-per-semantic-delivery constraint: a still-
applicable `permanent_failure` may return to `pending` only through that explicit
authorized retry, appending a new numbered delivery attempt and preserving its
prior permanent-failure evidence. `delivered` and `cancelled` rows cannot be
reopened by retry. Recreate any required sealed substitution through the
ordinary authorized credential path, never resurrect scrubbed ciphertext or
expired tokens. Unknown-delivery resend uses the separately
audited numbered-attempt authorization below and preserves the original
uncertainty; it is never inferred from a timeout or worker crash.

`skipped` and `coalesced` include structured reasons and never count as delivery
success; `coalesced` references its replacement. Schedule replacement/removal
keeps old failures recorded and disables retry. Closed-campaign skips are not
resurrected on reopen. Task success means that task's work completed, not that
its linked mail was delivered. Aggregate occurrence state must reflect all
required delivery work; any unresolved acceptance remains `delivery_unknown`.

Archive, purge, schedule replacement, and recovery use these complete sets,
not ad hoc tests such as state unequal to `running`. Task nonterminal states
are `queued`, `running`, `retry_wait`, and `abandoned`; occurrence nonterminal
outcomes are `pending`, `running`, and `delivery_unknown`. Their terminal
complements do not establish semantic fulfillment: failed/skipped/coalesced
reporting work must still satisfy the separate post-close coverage policy.
In particular, a coalesced obligation remains dependent on its replacement's
resolution. Outbox, publication, export, and purge domain states retain their
own additional guards. Under a purge gate, safely cancelled TaskRuns/outbox
rows use `cancelled`, whereas safely cancelled occurrences use `skipped` with
reason `purge_preparation`; no occurrence `cancelled` state is introduced.

The restore-maintenance gate is also checked at durable task creation and
worker claim. While it is active, only tasks bearing an allowlisted maintenance
type may run on the restricted queue; ordinary tasks remain durable but
unclaimable. The authoritative allowed types and prohibited side effects are in
the [restore specification](../operations/spec.md#restore). Clearing the gate
atomically installs the state/mode-specific admission policy before normal
workers can claim preserved work.

For an OutboxMessage of the current Campaign in the deployment's current
mode (`production`, or `testing` mail while
[paused in Testing](../admin-portal/spec.md#pause-and-resume-in-testing)),
dispatch also locks/rechecks the durable live-delivery-pause version
immediately before provider submission. While paused, schedulers and
submission transactions may materialize idempotent due occurrences/receipts,
but they attach a pause hold and create no dispatch hint. A worker holding an
older hint leaves the message pending/held without counting an attempt.
`operational` messages and explicit test-recipient sends are exempt by
immutable type; no Admin/caller flag can claim the exemption.

The pause control belongs to the campaign, and its holds to the current
mode: pausing, the new-message hold and resuming each act on the campaign's
messages of the mode the deployment is in. Neither mode change is admitted
while the pause is on (Start go-live refuses a paused campaign, Cancel
go-live a paused Production one), so a hold never outlives its mode. A
Testing pause stops sending only: Testing planning and preparation go on
and their new mail is held as it is created, and a Testing resume releases
every held Testing message with no recovery plan
([#531](https://github.com/epiphany40223/parishkit/issues/531)). In Testing
the pause is enforced by the pause hold, the Python dispositions and the
outbox state guard, which refuses to submit Testing campaign mail and
Ministry leader email while paused ("Testing delivery is paused"). The
database's dispatch and resend admission functions
(`stewardship_*_dispatch_live_v1`, `stewardship_delivery_retry_admitted_v1`)
keep checking Production's pause only: a Testing email they admit while
paused is held, or refused at submission, by those checks instead.

Production resume first computes the recovery/coalescing plan under the affected schedule,
occurrence, fulfillment, and outbox locks. Coalesced originals receive their
coverage rows, redundant pending messages become `cancelled`, distinct held
receipts remain selected, and only then does the transaction clear pause holds
and queue dispatch hints. Provider-submitting/unknown rows continue independent
reconciliation and are never selected as automatic duplicates. A race with
campaign close follows the post-close resolution workflow rather than sending
Family invitations/reminders.

Before creating or claiming campaign-scoped work, schedulers, web services, and
workers use the transactional campaign-work admission check. Existing queued/
retrying tasks are safely cancelled rather than claimed while a campaign work
gate (`CampaignWorkGate`) is held. Only the retired campaign purge design
acquired that gate, so nothing holds one today: an installation runs one
campaign and has no purge
([One campaign per installation](../spec.md#one-campaign-per-installation)),
and #145 removes the gate after the current campaign.

All campaign schedules are evaluated in that Campaign's immutable IANA timezone
snapshot but persisted as UTC due instants. DST folds run once; nonexistent
local times run at the first valid instant after the gap. Changing a draft's
campaign timezone recomputes its resolved boundaries and future previewed due
instants before Production readiness. The timezone cannot change once the
campaign is scheduled, so live and historical occurrences are never rebucketed
or recomputed because the Parish default changes.

### Configuration activation holds

A task that meets a configuration
[activation in progress](../data/spec.md#parish-and-integrations) waits it
out at claim, at each effect's admission, at each transition and at recovery,
then continues; its lease renewal retries within seconds instead of stopping
the run. If the wait runs out, a task not yet claimed stays waiting for the
next hint, a ParishSoft refresh settles as a held retry
(`source_refresh_held`, at INFO) that does not use up its provider-failure
retry allowance, and any other running task recovers through its lease as
usual. Holds are logged at INFO or WARNING, never as an ERROR task
failure; a mismatch with no installer running keeps its ordinary ERROR.

### Refused claims

A handler's admission may refuse a task's new work on purpose: Family and
other mail refuses a new send while sending is paused or stopped (an outage
pause, a SYSTEMIC stop), and other handlers refuse work their domain does
not admit at that moment. It does so at the claim and again at the effect,
just before the task's first domain write. A refused claim leaves the task
queued, unchanged, for a later hint. A refused effect comes after the claim
committed, so the task stays running until its lease expires and is then
recovered as [abandoned work](#durable-scheduling-and-task-execution). The
consumer logs either refusal as one `task_failed` process-log line at INFO
with `failure_kind` `task_not_admitted`, never as an ERROR and never as
`filesystem_unavailable`, also where the owner's gate refuses the claim by
raising a plain PermissionError; the pause or stop itself is reported by its
own entries
([#1659](https://github.com/epiphany40223/parishkit/issues/1659)). A
Family bulk batch that meets either refusal rolls that item back, claim
included, and leaves it queued for the per-task path without a
`task_failed` line.

Any other refused transition (complete, fail, retry, cancel, lease expiry,
recovery) contradicts the handler's own evidence, such as a Family delivery
completed before its dispatch is delivered, so it keeps an ERROR
`task_failed` line with `failure_kind` `task_transition_refused`. Every other
exception a consumer meets keeps its ERROR `task_failed` line and its own
category, so a real filesystem failure is still `filesystem_unavailable`.

### Worker queues and processes

Each consumer process executes one message at a time. The `worker` container
therefore runs two consumer processes so that long, provider-bound source work
never delays short work queued behind it
([#336](https://github.com/epiphany40223/parishkit/issues/336)):

| Process | Queues | Work |
| --- | --- | --- |
| Main worker process | `general`, `restore-general` | Exports, report facts and verification, operational collection and alert fanout, report emails, campaign lifecycle and every other general task |
| Source process | `general-source` | ParishSoft refresh (scheduled and manual), final setup load, setup staging cleanup, and the check and publication of [Update ParishSoft](#parishsoft-publication): every task that holds the `SourceMutationLease`, and that check, which holds none |

The handler registered for a task type names its queue; the scheduler publishes
each hint to that queue, and a process refuses a hint for a task type bound to
the other process's queue, leaving the durable row for the right consumer.
Both processes share the worker's configuration, credential mounts, SQL login
and broker identity. The main process starts the source process, forwards stop
requests to it so both drain within the container's grace period, and exits
if the source process exits or stays silent too long, so the container is
restarted as a whole. A stale heartbeat alone does not stop it: each late
observation is logged as a `helper_timed_out` entry (`source_helper`) with
the limit and the heartbeat's age, and only silence longer than twice the
container probe's limit stops the worker, logged the same way at `ERROR`.
A consumer that cannot prove its last task's lease renewal or helper process
stopped (an undrained renewal, an undrained or ownership-lost provider check)
stops consuming
([#386](https://github.com/epiphany40223/parishkit/issues/386)). It logs one
`task_failed` CRITICAL process-log line naming the failure's class and the
task, refuses every later hint (the durable task stays queued and is hinted
again), and stops Celery's loop with status 70 at its next check, after at
most one more drain cycle (a hint delivered in that cycle is dropped
unrun). The runtime then stops a sibling consumer the ordinary way (stop
request, drain within the grace) and exits 70, at once (`os._exit`) only if
the undrained renewal thread is still alive. When the sibling process is
the one that fails, it exits 70 and the main process sees an exited
sibling, so the container exits 1; if the runtime's own cleanup fails, it
exits 2. Compose restarts the container, and
the task's lease expires and the scheduler's recovery sweep takes it over
within its attempt budget, so a failure that recurs on every attempt ends
in the task's ordinary recovery failure rather than an endless restart
loop. The CRITICAL line is process-log only and opens no incident; the
durable trace is the timeout entry the drain failure wrote first
(`renewal_drain` or the helper's, at ERROR). Status 70 also means the
export read guard's hard stop (`os._exit(70)` after its deadline), which
logs its own `read_guard` timeout first; the two are told apart by those
entries.
Each process may hold a task connection, a lease-renewal connection and a
private timeout-log connection, so the worker login's limit is three times
the rollout overlap; because Compose stops a container before starting its
replacement, the overlap's slots serve the second process. The main
process's idle credential-acknowledgement pass runs only between messages.
A mail-dispatch consumer keeps its task connection between messages instead
of closing it after each one; see
[kept mail connections](../operations/spec.md#kept-mail-connections).
A runtime budget whose worker limit is
below six keeps one process on all three queues. The source queue shares the
general queue's broker exchange and name prefix, so the Valkey ACL generated
at provisioning already grants it.

The `mail-dispatch` container likewise runs two mail consumer processes by
default, so the launch's Family mail is prepared and sent two messages at a
time. Unlike the worker's processes, both consume every mail queue, and each
has its own batched Family mail helper and SMTP connection. A hint reaches
whichever process takes it first. Each message is still exactly one Task:
its claim locks the TaskRun row, checks that it is still queued and advances
its fence, so a hint taken by both processes runs once and the other claims
nothing. For scheduled Family mail the [bulk Family send](#bulk-family-send)
has a process claim several such Tasks at once, each still under its own
claim and fence. The
main process supervises the second exactly as the worker
supervises its source process, logging late heartbeats and a kill past the
drain grace as `helper_timed_out` entries for `mail_helper` with no
`helper` field (SMTP helper kills of the same kind name their helper). The
sibling's drain is bounded by what is left of the container's stop grace
period less a margin, measured from the first stop request, so the kill
and its entry come before Docker's; the worker's source process follows
the same rule. A SYSTEMIC mail fault stops both mail processes. The mail
login's limit is three times the rollout overlap for the same reason as the
worker's. The deployment setting `mail_consumers` (1 or 2, default 2) and
its one-command override choose the count; a mail limit below six keeps
one process. The daily sending limit's count is read from PostgreSQL, so
both processes share it; the per-process outage and sending-limit holds and
their bounds are described in the
[Family mail dispatch guide](../../../guides/stewardship-family-mail-dispatch.md#two-mail-consumers).

### Campaign lifecycle boundaries

The scheduler owns persistence of date-driven campaign transitions. On every
scan it inserts any due `start` or `close` CampaignBoundaryOccurrence with a
unique [execution-revision identity](../data/spec.md#campaign)
and queues an execution hint. A
restart scans from durable campaign state and creates overdue occurrences, so a
scheduler outage cannot permanently strand `scheduled` or `active` state.

The worker claims the occurrence, locks the Campaign and global current-
campaign record, and rechecks state, global mode, restore/purge gates, and the
resolved boundary. At or after start, `scheduled` becomes `active`; at or after
close, `active` becomes `closed`. Each successful or no-longer-applicable
occurrence is terminal and audited with intended boundary, actual transition
time, lag, previous/new state, and correlation ID. Transient failure uses the
ordinary durable retry/lease policy. A boundary applied more than 90 seconds
(the scheduler-health limit) after it was due writes one WARNING
`campaign_boundary_lag` log entry per occurrence, naming the task, the lag and
the limit. That entry raises no alert itself; a boundary task admitted late
counts toward the scheduler's
[due-work check](#late-work-during-a-bulk-family-send) like any other task.

For each Campaign, apply due boundaries in resolved-time order under the same
Campaign/global locks, irrespective of broker delivery order. If close arrives
while start is still unapplied, first materialize and apply the overdue start
and then close in one transaction, with distinct audit/occurrence outcomes.
An unapplied predecessor is not a reason to mark close no-longer-applicable.
Failure rolls back the ordered transitions and leaves recovery retryable. When
both are overdue, the intermediate active state is never externally visible
and does not dispatch campaign mail outside its interval. Restore release uses
the same ordered catch-up policy while its maintenance gate remains closed.

#### Retrying a failed start or close

The scheduler makes one task for each occurrence and never a second one, so a
start or close whose task failed for good (five attempts) stays unapplied until
an Administrator retries it on the task's page in Background work
([#4074](https://github.com/epiphany40223/parishkit/issues/4074)). Families are
let in and shut out by the clock all the same, but until the campaign is
marked closed, [Finish the campaign](../admin-portal/spec.md#finish-the-campaign)
stays unavailable and email held by a pause can't be released or cancelled.

The retry is one more run of the same chain, queued like the page's other
retries: no confirmation, the page's own request key (the same press again is
the same retry), and a refusal (409) for a second Administrator's. It does what
an undisturbed task does, so a start retried after the campaign's end closes the
campaign too. The page offers it only while it would do something, and otherwise
says why not:

- the campaign has started or closed since (the other boundary's task applies
  both when both are due);
- the campaign's dates were changed since, and a newer task does the work;
- the boundary is on hold for now (Testing mode, a restore under review, or
  other work that holds the campaign); the retry is offered again after that.

A failed start or close raises no alert of its own. While the close is
failed and the campaign's end has passed, Finish the campaign gives it as the
reason and links the task.

An end-date edit transaction replaces a not-yet-running close occurrence with
one with a fresh execution revision for the new resolved boundary, even when
that date was used previously. Replaced occurrences and task history remain
immutable; A → B → A creates three distinct execution revisions. It races safely
under the Campaign lock:
if closing wins first, changing the date requires the guarded reopen workflow.
The locked start date cannot be rescheduled after Production readiness. The
Admin portal and command line start this edit
([#912](https://github.com/epiphany40223/parishkit/issues/912)); nothing in
the product starts the reopen workflow yet (see the
[data model](../data/spec.md#campaign)).

If shortening the interval affects future Family-mail schedules, that same
transaction includes the complete Admin-selected reconciliation plan. Every
affected schedule receives a valid replacement revision or removal marker under
the schedule locks below, related cancellable work becomes terminal with the
specified reason, and the close occurrence is replaced only if every change can
commit. Provider-submitting or delivery-unknown affected rows reject the whole
transaction; no partial end-date or schedule change is visible.

Family portal access, submission, invitation, and reminder admission always
check both lifecycle state and the authoritative resolved half-open interval.
They deny that work immediately at close and never wait for the stored
transition; similarly, they do not admit it before start merely because a stale
state exists. Receipts and Administrator report emails whose covered event
or local-day interval completed while the campaign was active remain eligible
for their explicit post-close hold/resolution and report email policies. Boundary
recovery therefore reconciles durable state and side effects without creating
an access or delivery gap.

### Reopen token preparation

This section is the target design: v1 does not build reopen or automated
restore release, so no task prepares these tokens yet (BG-02.03; see the
[data model's status note](../data/spec.md#campaign)).

The existing general worker executes the reopen-readiness token task through
the durable claim/lease machinery. It needs only public token-encryption keys,
never the mail-dispatch private keys. It pins the preparation inputs, generates
random tokens, seals them, and inserts generation-scoped records in bounded
batches with atomic checkpoints. Retry does not replace already prepared
tokens within the same valid preparation revision.

Completion verifies exact eligible-Family coverage and the pinned inputs before
marking the generation ready. Progress does not activate tokens or reopen the
Campaign. A stale/cancelled/superseded task cannot publish readiness or activate
a generation; failed/cancelled staging is scrubbed by idempotent cleanup. The
short activation transaction belongs to the
[Admin reopen workflow](../admin-portal/spec.md#reopen-a-closed-campaign), and durable
generation/invalidation rules belong to the
[data model](../data/spec.md#family-campaign-identity).

The same preparation service supports restore readiness on `restore-general`,
using a restore-instance/credential-epoch fence rather than reopening a
campaign. A superseded restore instance cannot publish or activate its work.
Its final activation belongs to the
[restore release workflow](../admin-portal/spec.md#restore-release).

Before submitting any credential-bearing message after restore, dispatch must
verify that sealed substitutions reference the currently admissible generation
and credential epoch. Stale material is scrubbed and never sent. Only after the
ordinary delivery-state, eligibility, schedule, pause, and restore-hold checks
authorize that same delivery may the worker re-render/reseal its credentials
from the new active generation. Preserve the outbox identity, semantic key,
attempt history, and delivery holds; this is not a new mailing. A restored
`submitting`/`delivery_unknown` outcome must be reconciled under the existing
uncertainty policy before any resend. If a required current token is unavailable
or the campaign is closed, follow existing credential-free/closed-mail policy
or block that rendering; never fall back to a restored token. Readiness tests
use only non-authenticating placeholders.

### Production-transition cleanup

Starting Production cleanup atomically acquires the Campaign go-live gate and
creates one idempotent cleanup TaskRun. The campaign-work admission service
rejects new Testing submissions, test sends, campaign edits, and ordinary
Testing campaign work while the gate is held. Workers holding older hints
recheck the gate before mutation. Source refresh, cleanup itself, the
[go-live sequencing](#go-live-sequencing) and operational notifications are
the only admitted background work; scheduled refreshes
[wait for the go-live](#refreshes-wait-for-go-live).

The cleanup worker selects only rows captured by the request inventory and
deletes them in bounded transactions ordered by stable primary key. This
includes Testing submissions/workflows/audit detail, `testing_override` outbox
rows, and their Testing-only ScheduleOccurrence and ScheduleFulfillment rows.
Each batch commits its high-water checkpoint and deleted counts with the
deletion, making retry safe after interruption. The scan budget limits examined
inventory candidates, not just deletions after dependency filtering. A durable
numeric position in the sealed canonical inventory permits scan-only checkpoints
over blocked parents; later passes revisit them after their children are removed.
Retained scan positions contain no Family or Member identifiers. A complete pass
without any deletion fails instead of indefinitely renewing an unproductive task.
It validates campaign ownership
and immutable Testing routing on every batch, never follows broad cascades, and
cannot select live or operational data. The inventory never selects a
Family code, code fingerprint, link generation or link token: the draft's
links are made before go-live and kept (#205,
[production safety](../architecture/spec.md#production-safety-with-real-testing-credentials)).
Completion verifies that no inventoried
sensitive Testing detail remains before marking the request
`cleanup_complete`.

The worker never changes global mode or Campaign lifecycle. Those changes occur
only in the final Admin-confirmed transaction. Cleanup failure enters retry wait
with sanitized status. Exhausting automatic retries enters durable
`cleanup_failed`, retains the gate/checkpoints, emits a deduplicated CRITICAL
event, and offers explicit Admin retry or safe cancellation. Cancellation stops
at a safe batch boundary, releases the gate transactionally, and leaves
completed deletions intact.

### Go-live sequencing

> **Status:** built ([#462](https://github.com/epiphany40223/parishkit/issues/462)
> for the hold, `campaigns/go_live_sequencing.py`; slice 3
> of [#1585](https://github.com/epiphany40223/parishkit/issues/1585) for
> **Start go-live** beginning attempt 1 and the Prepare step's Retry,
> Refresh and check again and Stop go-live;
> [#205](https://github.com/epiphany40223/parishkit/issues/205) code PR 1
> for go-live without link preparation, which retired the scheduler's
> go-live producer). The local seeding tool still starts cleanup without
> an attempt.

Between **Start go-live** and **Confirm Production** on the
[Go live page](../admin-portal/spec.md#go-live-page), the system runs the
steps in order by itself. Start go-live (the Apply of the Check step's
Start go-live dialog) begins attempt 1 in the same web transaction that
creates the transition request, acquires the gate and queues cleanup; the
page's Prepare step shows the progress, always for the request's current
[attempt](../admin-portal/spec.md#go-live-page):

1. **The attempt's full refresh.** Start (attempt 1) and **Refresh and
   check again** (each later attempt) queue it in the web transaction as an
   ordinary [manual request](#manual-request) whose actor is the
   Administrator who clicked. Its command identity is derived from the
   transition request and the attempt number (a UUIDv5 of the request id and
   `refresh:<attempt>`), so a repeated click or a crash cannot queue a second
   refresh for the same attempt, and a new attempt always gets a new one.
2. **Check the links.** Go-live prepares, replaces and discards no link
   ([real credential lifecycle](../architecture/spec.md#real-credential-lifecycle)):
   the Testing draft's links are made by the population run, so a go-live
   started before the draft had links gets them from its own refresh, and
   each later promotion adds any missing link in its own transaction. The
   link stage is done once cleanup is `cleanup_complete`, the attempt's
   refresh (or a later full refresh) has promoted and the campaign's active
   generation covers every Portal-eligible Family. If that refresh promoted
   but the links are still missing (their step failed), the stage shows it
   and **Refresh and check again** starts an attempt whose refresh tries
   again. Confirm Production's SQL guard checks the same coverage. A
   promotion never makes the active generation stale, so there is no
   re-preparation.
3. **Retry failures.** A failed cleanup keeps its existing automatic
   retries. When they are exhausted, the step shows its failure and
   **Retry**, which retries the same task through the existing web retry
   path and changes no data. (The data-changing action is always named
   Refresh and check again.)
4. **Stop at the hold end.** Once the attempt's
   [hold end](#refreshes-wait-for-go-live) has passed, the page offers
   Refresh and check again.

The scheduler runs no go-live producer: nothing between the Administrator's
actions confirms Production, starts cleanup, retries a task or changes
global mode or campaign lifecycle. Progress and attempts are read from the
transition request, its audit events, the refresh requests and the
campaign's link generation. Nothing runs for a deployment whose campaign is
live in Production, because it has no open transition request.

**Before #205.** Until #205's first code change, the scheduler's go-live
producer prepared inactive links through the existing owner once cleanup
was complete and the attempt's refresh had promoted, discarded and
prepared them again (at most four preparations per attempt) whenever a
promotion made them stale, and stopped with "ParishSoft data keeps
changing". The upgrade that retired it refuses to run while a go-live is
in progress, so no such preparation is left.

**Migration 0025.** Before it, only the web login could record link preparation or
its discard, and only for a current Administrator: the
`stewardship_production_tokens_intake_v1` trigger, shared by
`stewardship_production_tokens` and `stewardship_production_token_cancel`,
refuses any other session user. Frozen migration 0025 replaces that one
function (with `CREATE OR REPLACE`, keeping `SECURITY DEFINER` and the
`search_path`, and ending in a DO block that refuses to commit unless the
new body is installed, tested against the previous definition):

- the scheduler login (`pk_stewardship_scheduler`) is admitted beside the web
  login;
- for the scheduler the actor must be the transition request's
  `initiated_by_id`, who must still be a current Administrator
  (`stewardship_export_authorized_v1`), and the request must be
  `cleanup_complete`, the one gate-owning state in which links are prepared.
  For a discard, the request is the transition of the preparation being
  discarded. The web login keeps today's check;
- every other check is unchanged: READ COMMITTED, the work-order lock, an
  attributed actor, current scope, an available slot, the exact task root,
  and the refusal "Selected live links cannot be cancelled" for a
  generation that is active or selected.

The retry check, `stewardship_production_tokens_task_pin_v1`, is not
changed: retries are created only by the web's `retry_failed`. The scheduler
already reads both tables; its grants gain only `INSERT` on them, through the
grants registry and the upgrade's database-grants step. Since #205 the
scheduler makes no such request (its go-live producer retired); the
admission stays, with nothing left to admit, and no migration removes it.

### Schedule replacement and removal

Editing or removing a schedule is one database transaction that locks its
definition/current revision and related occurrence/outbox rows. Before the
Admin confirms, the UI presents counts for successful fulfillment, safely
cancellable work, terminal failures, and blocking in-flight/unknown work.

Changing the campaign timezone replaces affected schedule revisions. Changing
campaign start/end dates also replaces the revisions of
[report emails](../report-emails/spec.md#repeating-sends) whose repeat bounds
follow the campaign's dates, because those dates determine their semantic
slots; unchanged in-range Family
mailings retain their revision. Returning to an earlier date range creates a
new revision, never rewinds cancelled history, and still excludes fulfilled
semantic slots. The same preview, blocking and atomic cancellation rules apply.

Malformed/shared delivery bindings and contradictory occurrence/outbox outcomes
also block replacement. An occurrence writer cannot finalize an outcome that
contradicts its linked terminal delivery result, or mark work succeeded/skipped/
coalesced while the message remains pending/retry-wait. A later truthful provider
result must still be journaled. Existing conflicting history requires operator
investigation and separately authorized repair, not automatic rewriting, retry,
recall or a schedule-edit bypass. Coordinated dispatch/recovery owners must
reconcile their outcome handoff before allowing replacement.

The change is rejected while an old-revision outbox row is `submitting` or
`delivery_unknown`, or waits to be resent after an idempotent-retry
resolution; while an old-revision occurrence is `delivery_unknown`, is
`running` with no message yet, or is `pending` while its task is running or
abandoned. The Admin must wait for provider submission to finish or resolve
the unknown result. A change confirmed meanwhile, such as a corrected text of
the email being sent, stays with the configuration installer, which tries it
again until nothing blocks it; Change status
[says why it waits](../ui-conventions/spec.md#review-apply-and-change-status).
Otherwise the transaction creates the replacement
revision or removal marker, changes every old-revision `pending` or `retry_wait`
outbox row to `cancelled`, marks every old-revision `pending` or `running`
occurrence `skipped` with reason `schedule_replaced` or `schedule_removed`,
and cancels their waiting (`queued` or `retry_wait`) tasks. A running task
keeps its lease and finds the terminal occurrence at its next check.
Workers holding pre-submission execution hints recheck the locked durable state
and cannot submit cancelled work. Failed old-revision occurrences keep their
recorded failure and are counted; a database guard refuses to retry an
occurrence whose revision is no longer current.

Successful old-revision deliveries cannot be recalled and remain fulfillment
of the stable logical schedule. The new revision creates work only for semantic
targets/slots not already fulfilled; removing a schedule creates none. The
transaction records old/new revisions, all affected counts, and the confirming
Admin in audit history. Failure rolls back both the revision change and every
cancellation.

A [stopped send](#stopping-a-family-send) is changed the same way (see
there for which changes reach it). Its new revision is a new send, not
stopped, so the Families the stop skipped are owed it, as is every Family
whose slot is not fulfilled.
[Send to the rest](#sending-a-stopped-send-to-the-rest) makes exactly such
a change, due at once.

A report email's revision may carry `skip_dates`
([#1658](https://github.com/epiphany40223/parishkit/issues/1658), the
editor's [Skip and Send selected sends](../report-emails/spec.md#skip-and-unskip-sends)): slot
keys, as its [slot basis](../report-emails/spec.md#slot-keys) names them,
that it never sends, and `paused_ranges`, the intervals in which it sent
nothing ([pause and resume](../report-emails/spec.md#pause-and-resume)).
While its last interval is open the scheduler makes nothing of the report at
all, not even a missed send from before it.
Skipping, pausing and resuming are revision replacements like any other
edit, so old-revision work is cancelled and counted as above. Every
evaluator leaves those sends out (`SchedulePlan.page` and `next_slot`
advance their cursor past them, as past a wholly skipped civil day), so
planning, catch-up, recovery and every forecast agree. The database
enforces them in these places: the canonical slot check
(`stewardship_catchup_due_v1`) answers no slot for a skipped or paused send,
so no page or catch-up proof requires an occurrence for it; the occurrence
guard (`stewardship_occurrence_guard_v1`) refuses to insert a report
occurrence for a skipped send from any writer, in any mode; the worker's
write admission refuses one for a paused send too
(`stewardship_report_email_write_admitted_v1`, and in catch-up
`stewardship_catchup_occurrence_shape_v1`); and the report page proof
accepts such a send without an occurrence while still refusing any other
missing slot (frozen migration 0121 introduced this for the digests; the
[conversion](../report-emails/spec.md#database-functions) carries it to
reports). A skipped or paused send has no fulfillment, so a later revision
would otherwise re-arm it as missed: every later revision keeps its past
skip dates and closed pause intervals. A revision that moves the report's
sends (a new rule, time or campaign dates) drops each skip of a send still
ahead that is no longer a send, so it cannot apply again if the report
later moves back; the review lists those. A skip is refused once the send's
time has passed or it has a Production occurrence; a Testing rehearsal's
occurrence does not block it. Only report emails take skip dates; Family
mail never reads them.

Missed occurrences catch up once when services recover. Before executing, the
worker rechecks global system mode, campaign state, and recipient eligibility.
Every missed occurrence retains its own durable outcome, but semantically
redundant mail is coalesced rather than delivered in a burst. A coalesced record
names the selected replacement occurrence and reason and transactionally writes
a `coalesced` ScheduleFulfillment for the original semantic slot. The coverage
row prevents a later schedule revision from rearming that slot and never counts
as provider success. A missed Family mail after campaign close is skipped with
a durable reason, while report emails coalesce their missed sends into one
recovery send as
[catch-up, recovery and holds](../report-emails/spec.md#catch-up-recovery-and-holds)
defines.

A semantic occurrence covered by an unreviewed or assumed-delivered
`RestoreDeliveryHold` is excluded from automatic missed-work selection and
coalescing. The hold does not satisfy provider-delivery statistics and does not
block a different future reminder schedule. A resend-authorized hold creates
one explicitly linked recovery occurrence; normal idempotency and ambiguous-
acceptance handling apply to that attempt.

### Activation catch-up

Direct draft-to-active Production activation commits one
`ActivationCatchUpDemand` and one durable task together with the lifecycle/mode
change; a broker hint is emitted only after commit and is recoverable by the
ordinary scheduler scan. The demand's unique activation-request key prevents
repeated confirmation or lost responses from creating another catch-up run.
Its cutoff is the activation instant, not the worker's eventual start time.
Reuse the shared missed-work planner, revision-specific occurrence keys, and
semantic fulfillment constraints; do not introduce a second kind of scheduled
email or delivery identity.

The general worker enumerates targets/slots through the cutoff with stable
keyset cursors and bounded transactions: one Family of the activation-time
cohort per batch (planned by the shared Family planner), then each report
email schedule in batches of at most 100 occurrence outcomes. Persist occurrence/outbox/coverage changes and progress
checkpoints atomically. No batch performs provider calls or holds the global
activation locks while scanning the corpus. For a Family with many overdue
schedules, or a report email covering many days, stage the coalescing decision and
coverage across bounded batches; release no selected message until all of that
group's covered slots are durable. Interrupted retries resume the same demand
and checkpoints; explicit failed-task retry uses the canonical linked retry
chain without resetting the demand or duplicating semantic work.

While the demand is unfinished, all initial/reminder and scheduled report email
dispatch for that campaign observes a durable preparation hold, including mail
materialized by ordinary scheduler scans or source-triggered catch-up. Check
the hold at claim and immediately before provider submission; it is not a
client flag or merely missing broker hints. Concurrent producers use the same
planner, schedule/fulfillment locks, and occurrence keys and cannot dispatch an
older choice before coalescing completes. Direct submission receipts and
operational notifications are not held by this preparation hold, but retain
all their existing pause/restore and other admission checks.

Recheck current schedule revisions/removal markers, semantic coverage, live
responses, recipient eligibility, campaign dates, and other admission gates
as each group is processed. A removed/superseded schedule cannot be revived by
its pinned activation version. Work newly due after the cutoff belongs to the
ordinary scheduler; it remains held until preparation completes, then follows
ordinary missed-work/coalescing checks before dispatch rather than sending a
backlog blindly. If the campaign closes first, remaining Family invitations/
reminders receive durable skipped outcomes, while report emails follow
[archive and post-close sends](../report-emails/spec.md#archive-and-post-close-sends).

When replacement cancels an aggregate that already has committed coverage,
retain and follow the [immutable recovery lineage](../data/spec.md#schedule-revisions-and-fulfillment).
Restarting enumeration under current configuration must not drop the dates
already assigned to its predecessor or reinterpret that predecessor as delivered.

Completion verifies all cutoff work has durable outcomes/coverage, records
aggregate counts, and atomically marks the demand complete and releases only
its preparation hold. Ordinary scheduling recovers dispatch hints afterward;
other holds remain effective. Failure leaves the demand unfinished, preserves
checkpoints/hold, and exposes retry with normal task escalation. Archive and
purge quiescence include the demand independently of TaskRun terminality; an
empty occurrence table or terminal failed task is not proof of completion.
Restore preserves the demand and ordinary work remains paused by the restore
gate until its existing release policy permits recovery. This workflow changes
direct activation catch-up, not the separate restore-release confirmation or
live-delivery-pause semantics.

### Mode routing

Testing routing is global for campaign communication: Family mail, submission
receipts, report emails (scheduled, manual and test sends, and previews), and
test sends,
including the chosen-Family test sends (outbox purpose `family_test`, Testing
mode only), which never create or satisfy a scheduled occurrence. The general
worker's `family_mail_test` task prepares each one; a restore review, a campaign
work gate or a dirty or stale source population holds it without spending its
retry budget, while a lasting loss of scope (at dispatch too: the requesting
Administrator's authority, or the template leaving every current invitation
and reminder schedule), a Family that stays ineligible
after a clean reconciliation or preparation that keeps failing cancels it, so
no test message is left unfinished. A scheduler sweep settles tickets whose
task ended.
Those messages have routing class `testing_override`; the envelope has only the
single configured Testing recipient, and the subject and both body alternatives
prominently identify Testing and safely name the intended recipients. Production
applies none of these overrides. A Testing report email's figures count the
rehearsal's answers
([Testing figures](../report-emails/spec.md#testing-figures)), as a Testing
Ministry leader email's counts do; both still go only to the Testing
recipient. Testing
Family mail carries each Family's real code and link
([Testing use of real credentials](../architecture/spec.md#testing-use-of-real-credentials)),
so this routing is what keeps them from reaching a Family before go-live.
[Ministry leader emails](#ministry-leader-emails) are routed the same way,
although they belong to no campaign: in Testing each goes only to the Testing
recipient recorded with its request, its subject starts "[TEST]" and both
bodies first name the leader it was meant for, as report emails do.

Safety-critical operational notifications are exempt. Operational incident
alerts (see [critical errors](#critical-errors-and-notification)) and
security-event alerts have routing class `operational` and are sent
individually regardless of global mode: an incident alert to every current
Administrator user's address, a security alert to the Administrators
recorded when its event was raised. Optional Slack routing is likewise
unchanged. Their subject identifies the current deployment mode, but their
content contains no Family/Member data, credentials, rendered campaign content,
or access links; the one link in an incident alert opens an Admin page only
after sign-in. Classification is fixed by notification type rather than an
Admin-editable template or caller flag.

## ParishSoft refresh

A singleton durable PostgreSQL `SourceMutationLease` covers scheduled and
manual refresh (and the retirement of a quick update queued before #1147),
ParishSoft publication execution, and the source retention
each refresh runs first (its `compaction` phase; see
[temporary retention and housekeeping](../operations/spec.md#temporary-retention-and-housekeeping)).
Its row stores owner task,
monotonically increasing fencing token, phase, heartbeat, and expiry. Claim,
renewal, release, and takeover use short row-locking transactions; no database
connection is held while waiting on ParishSoft. No refresh may run concurrently
with another refresh or with publication writes.
Every task that holds this lease runs on the worker's separate source process
([worker queues and processes](#worker-queues-and-processes)), so a refresh
never delays exports or operational collection.

The owner heartbeats throughout external work and revalidates its fence before
each upstream write and immediately before snapshot promotion. Just before the
promotion's transaction it commits 300-second task and source leases, longer
than the promotion's 120-second statement budget, and holds its control lock
from then through the promotion, so no renewal comes between; later renewals
never ask for less than that lease has left
([#386](https://github.com/epiphany40223/parishkit/issues/386)). A worker
that dies during or just after a promotion therefore leaves its task and the
source lease held for up to 5 minutes before recovery takes them over,
rather than about one; that delay is accepted. Loss of ownership
stops further calls and prohibits promotion. Takeover is allowed only after both
lease expiry and the configured maximum external-request timeout plus safety
margin, limiting overlap with a request initiated by an abandoned owner. An
ambiguous already-started ParishSoft write still follows publication
reconciliation rather than being assumed undone. Publication preflight merely
records a source version in a short transaction; it holds no mutation lease or
database lock while fetching data or awaiting human confirmation.

### Refresh schedule

Scheduled refreshes follow one daily schedule of local times, in the refresh
schedule's time zone (the current campaign's, else the parish's), each a
[full cycle](#full-cycle)
([#632](https://github.com/epiphany40223/parishkit/issues/632)). Quick
updates (delta refreshes) were removed in
[#1147](https://github.com/epiphany40223/parishkit/issues/1147); see
[quick updates removed](#quick-updates-removed). The Administrator edits
it on the
[ParishSoft refresh schedule settings](../admin-portal/spec.md#parishsoft-refresh-schedule-settings);
the research behind this design, its open decisions and its delivery order
are in the [refresh schedule plan](../../../plans/stewardship/refresh-schedule.md).
How old the data is, and when that alarms, follows from this schedule as
[ParishSoft data age and connection](../operations/spec.md#parishsoft-data-age-and-connection)
defines. A schedule saved before this form keeps its slots, slot identities
and commands until the Administrator changes it (see
[stored schedule and upgrade](#stored-schedule-and-upgrade)); how its data
age is judged and what the bulk-send hold does change for every schedule.

#### Schedule entries and rules

The schedule is built in layers, in this order, as an iCalendar recurrence
set is built from rules, added times and excluded times:

1. **Rules.** "Full every N minutes from a start time to a last time": N is 15,
   30, 60, 120, 180, 240, 360, 480 or 720, the times run from
   the start time in steps of N up to and including the last time, and the
   last time is at or after the start time (a schedule that crosses midnight
   uses two rules). Times are counted from the rule's start time, not from
   midnight.
2. **Single times.** "Full at a time".
3. **Exceptions.** Times, or from–to ranges whose start is included and end
   excluded and whose end is after the start, that remove any time, for
   example "except 12:00" or "skip from 22:00 to 23:00".
4. **Automatic exclusions**, decided when each slot falls due (see
   [skipped around Family emails](#skipped-around-family-emails)).

The precedence and coverage layers, which decided when a full time replaced
a quick one ([#630](https://github.com/epiphany40223/parishkit/issues/630)),
went with quick updates in #1147.

Layers 1–3 give the **daily times**: at least one full time, and at most 96
times in all, which the spacing rule already implies. There is no other cap;
the [settings page](../admin-portal/spec.md#cost-and-freshness-summary) shows
the cost instead. New times are on the quarter hour (:00, :15, :30 or :45);
a full time already stored off the quarter hour (say 02:10) is kept while the
Administrator keeps it, but no new one can be added. The earliest full time
is the **nightly refresh**, which never waits for a Family send; every other
full time is a daytime refresh that
[waits for a bulk Family send](#daytime-refreshes-wait-for-a-bulk-family-send).
The schedule is the same every day of the week.

#### Spacing

Any two daily times must be at least 15 minutes apart, measured on the wall
clock around midnight (23:45 and 00:00 are 15 minutes apart and allowed; a
kept 23:50 and 00:00 are 10 minutes apart and refused). Refusals name the two
conflicting times. On a
daylight-saving day two times may resolve to instants closer than 15
minutes, or to the same instant; refreshes still never overlap, because the
mutation lease serializes them.

#### Skipped around Family emails

When the schedule's **skip refreshes around Family emails** setting is on
(the settings page starts it on only when no schedule is stored, and off
for an existing schedule it shows converted; a document without
`refresh_rules`, that is every existing schedule, has no such setting and
never skips, so nothing changes until an Administrator saves a schedule with
it on), the deployment is in Production mode and Production delivery
is not paused, the scheduler skips a scheduled refresh (other than the
nightly) whose due instant falls inside a Family email's window. A window
includes its start and excludes its end:

- **Reminder:** from the
  [lead window's](#preparing-ahead-of-the-due-time) start (two hours before
  the due time) to the end of its send.
- **Initial invitation:** from its due time to the end of its send, since it
  is not prepared ahead.
- **End of the send:** while the occurrence still has active Family send
  work, the window stays open, but never past its due time plus the
  two-hour send allowance (`SEND_ALLOWANCE`). Before its due time, and once
  that work is done, the end is the estimate: the due time plus the
  **estimated send length**, rounded up to 15 minutes, at least one hour and
  at most that same allowance. A send that is retrying or stuck therefore
  cannot keep refreshes skipped: from the cap on, scheduled refreshes are
  decided as usual, the
  [bulk-send hold](#daytime-refreshes-wait-for-a-bulk-family-send) holds them while the
  send is still active, and the alarm applies with that hold's allowance.
- **Active work for one occurrence:** the hold counts active work globally;
  the window counts the same states for this occurrence only, that is Family
  messages whose semantic key is this occurrence (pending and not paused,
  waiting to retry or being submitted) plus this occurrence's preparation
  tasks (queued, running or waiting to retry), with the same minimum of 10
  pieces below which a send's tail no longer counts, and the same rules that
  a retry or a sending limit's deferral counts only once it is near and that
  an email that only a person sends again does not count.
- **Estimated send length:** for the campaign's most recent completed
  Production occurrence of the same kind (initial invitation or reminder),
  else of the other kind, the time from its due time until its last Family
  message reached a final state; one hour when the campaign has none. An
  email that only a person sends again does not keep a send from being
  completed, and its time is not part of the length.

Windows come from the current revision of each upcoming or still-sending
scheduled Family email of the current campaign. While Production delivery is
paused nothing is skipped, as the bulk-send hold already lets a paused send
keep its refreshes; once delivery resumes, a still-sending occurrence's
window applies again. Testing mode has no windows.

**The decision is made once and kept.** Windows change as schedules move and
sends finish, so the scheduler decides each slot when it first falls due and
records the decision durably in the **slot decision record** (the slot
identity, due instant, kind, the decision `skipped` or `held`, and the
window's cause for a skip), in the same transaction in which it would
otherwise have created the slot's refresh. Each loop looks at every due,
undecided slot (one with no refresh and no decision, today or yesterday),
including the slots that fell due while the scheduler was down, which are
decided against the windows as they are when the scheduler returns. Inside a
window such a slot is recorded as skipped, and held by the bulk-send hold it
is recorded as held; otherwise only the latest full slot gets a refresh,
and older undecided slots stay undecided, with no
row and no refresh. There is no backlog replay. A slot that is recorded as
skipped is never created later, and a slot whose refresh exists is never
skipped later. A slot recorded as held stays due: if a moved reminder's
window later covers it, it is not turned into a skip, and it can still run
as the catch-up. The
[data-age alarm](../operations/spec.md#parishsoft-data-age-and-connection)
treats a recorded skip as "not due", so a later change to the windows cannot
turn a deliberate skip into a missed refresh. A skipped refresh is not moved,
and nothing replaces it: when the latest due full slot is skipped, the
scheduler creates no slot for it, rather than falling back to an older one,
and the next scheduled time runs as usual. The one exception is a held
slot: when the hold ends and the latest due slot was skipped, the newest
held slot is created as the catch-up, because it was due and the alarm is
counting it.

**Skipped and held are different.** In each loop the scheduler first applies
the windows, then the
[bulk-send hold](#daytime-refreshes-wait-for-a-bulk-family-send), to a slot that is
due, undecided and not the nightly:

1. inside a window: the skip is recorded, and the slot is **not due**: it
   never runs and the alarm ignores it;
2. otherwise, held by the hold: the hold is recorded, and the slot **is
   due**: once the hold ends it runs as the catch-up if it is still the
   latest due slot, or the newest held one after a skipped latest slot, and
   is otherwise superseded by a later slot's refresh; the alarm counts it
   with the hold's allowance;
3. otherwise, and only for the latest due full slot, its refresh is
   created; an older slot stays undecided.

**The slot decision record** is a table written only by the scheduler, its
`slot_key` unique, so a slot has at most one decision and a held slot can
never later be recorded as skipped. Each row carries the same inputs as the
tick its slot would have, and its configured time follows the tick's rules:

- a full slot at a listed time: that time, which is part of the slot key;
- a legacy hourly or quarter-hour full slot: the nightly time, as its tick
  records, which is also part of the key;
- a schedule-change catch-up (see
  [ParishSoft data age and connection](../operations/spec.md#parishsoft-data-age-and-connection)):
  the nightly time, with cause `catch_up`; it is not part of the slot key.

A database guard on insert requires the same scheduler and work-order
ownership as the refresh-tick guard, a `slot_key` that equals the identity
derived from the row's inputs, the same cadence check the tick guard makes
for the row's cause (a listed full time resolved through the shared
daylight-saving rules; for a legacy schedule a UTC quarter hour or hour as
`full_refresh` says; for `catch_up` the instant the applied schedule took
effect), and a due instant that is not in the future;
it refuses a skip for a slot that already has a tick, and the refresh-tick
guard refuses a tick whose slot was recorded as skipped (a held slot's tick
is admitted). Rows are removed by the
[temporary retention housekeeping](../operations/spec.md#temporary-retention-and-housekeeping)
after eight days, beyond the seven-day preview and every lookback that reads
them.

The nightly refresh is never skipped; when it falls inside a window the
settings page says so and the existing lead-window WARNING still fires (see
[preparing ahead of the due time](#preparing-ahead-of-the-due-time)). These
windows are planning; the [bulk-send hold](#daytime-refreshes-wait-for-a-bulk-family-send)
still applies on top of them to any send that is actually running.

A schedule-change catch-up (see
[ParishSoft data age and connection](../operations/spec.md#parishsoft-data-age-and-connection))
is never skipped: it replaces a slot that was already overdue, so it is
only held, like a daytime full refresh. Only a schedule with the skip
setting on records slot decisions; every other schedule creates its slots
exactly as before, except that a slot already recorded as skipped never
runs, even after the setting is turned off. With the setting on, the
windows are read in every scheduler loop, before the scheduler takes the
work-order lock (`source/send_windows.py`), and only while the current
campaign is live in Production; if the mode, the current campaign or its
pause has changed by the time the lock is held, that loop decides nothing. Slots due before the
skip setting last took effect (the start of the latest unbroken run of
configurations that skip) are never decided, so turning the setting on
cannot turn an already overdue slot into a skip. If the database guard
refuses a decision (inputs that moved since they were read, or a defect),
only that decision is rolled back: the loop's other slots still run, a
refused skip of a latest slot lets that refresh run, and the refusal is
logged once per scheduler process as the `refresh_decision_refused`
category (see the
[operational alerts guide](../../../guides/stewardship-operational-alerts.md#process-log-warning-categories)).
One edge is accepted: a full slot's identity includes its configured time,
so if a daytime full time is skipped and the same day that time becomes the
nightly time, the nightly slot has the skipped slot's identity and does not
run that day; the next day's runs as usual.

#### Slots, identities and daylight saving

Every daily time is a wall time in the refresh schedule's time zone,
resolved for each day through the shared daylight-saving resolver of
[schedules](../ui-conventions/spec.md#schedules): a repeated time (clocks go
back) runs once, at its earlier instant, and a time in the missing hour
(clocks go forward) runs at the first real instant after the gap. On the day
clocks go forward, times in the missing hour coincide, and a full time there
runs as today (the nightly wins a tie, then the later wall time).

The scheduler creates at most one full slot per loop, the latest full time
that has fallen due, today or yesterday, unless that latest slot is skipped
(see [skipped around Family emails](#skipped-around-family-emails)), plus
the schedule-change catch-up. It creates no quick slot (see
[quick updates removed](#quick-updates-removed)). After downtime only that
latest slot runs. Slot identities keep their existing inputs (the source
scope, time zone, cause, due instant and the configured time), so a full
slot's identity does not change while its configured time is kept.

The database's refresh-tick guard accepts a full tick only at a listed time,
resolved the same way (#465); its branches for quick ticks are unchanged and
unused. It finds when the current schedule took effect, for the
schedule-change catch-up, by comparing each activation's schedule normalized
with the same defaults as the scheduler (`stewardship_refresh_schedule_v1`,
which a test keeps in step with `cadence.refresh_settings`). That
comparison still includes `delta_refresh` (default `quarter_hour`) and
`quick_refresh_times`, so `cadence.schedule_identity`, which
`data_age.schedule_runs` uses, compares them too: a change of only those
settings still starts a new schedule run, though nothing schedules them.
The guard's listed-time check and the slot decision record were two forward
migrations, the guard change first and the table with the exclusions, under
the
[post-launch schema policy](../operations/spec.md#post-launch-schema-policy).
Issue #1147 made no migration, so the guard stays as it is.

#### Stored schedule and upgrade

The schedule is stored in the ParishSoft integration's settings as optional
keys added to the `source-cadence-v8` settings, as #465 added its own, so
every earlier document stays valid:

- `full_refresh_times`: the sorted, unique daily full times, with no cap of
  eight beside `refresh_rules` (a document without them keeps the old
  limit of eight and no spacing rule); the earliest is also `nightly_time`;
- `quick_refresh_times`: before #1147, the sorted, unique daily quick times;
  a new or changed schedule has none;
- `delta_refresh`: `off` for a new or changed schedule (the v8
  rules-schedule shape requires `times` or `off`); before #1147, `times`
  when there were quick times;
- `full_refresh`: `daily`;
- `refresh_rules`: the rules, single times, exceptions and the skip setting
  as the Administrator entered them, so the page can show and edit them.
  It has exactly three fields: `rules`, a list of one to 64 rows, each
  either `{"kind", "at"}` or `{"kind", "every", "from", "to"}` (`kind` is
  `full`, or `quick` in a row stored before #1147; `every` one of the rule
  intervals in minutes, and `to` at or after `from`); `skips`, a list of up to
  16 rows, each `{"at"}` or
  `{"from", "to"}` with `to` after `from`; and `skip_around_family_emails`,
  a boolean. The row counts are the
  [schedule editor](../admin-portal/spec.md#schedule-editor)'s caps, one
  limit for every path that authors or changes a schedule (the page, the
  command line, imports), so a schedule saved since can be saved back from
  the page ([#936](https://github.com/epiphany40223/parishkit/issues/936)).
  A schedule already stored, or carried unchanged into a new version, keeps
  the earlier bound of 96 rows of each kind, so a version accepted before
  the caps never makes the configuration unreadable or blocks later changes.
- `refresh_schedule_mode`: `basic` or `advanced`, the editor mode the
  schedule was last saved in
  ([#1122](https://github.com/epiphany40223/parishkit/issues/1122)), present
  only beside `refresh_rules`. It is presentation only: the
  [schedule editor](../admin-portal/spec.md#schedule-editor) reopens in it,
  nothing that runs refreshes reads it, and it is never key scope. Adding it
  is a settings shape change, not a database migration.

The v8 schema checks only the shape: canonical `HH:MM` times, sorted and
unique lists, the nightly time as the earliest full time, no time in both
lists, a closed set of rule fields and 15-minute spacing. Listed quick times
and `delta_refresh: times` appear only beside `refresh_rules`, which in turn
requires `full_refresh` `daily` (or absent) and `delta_refresh` `times` or
`off`.

**Stored quick settings after #1147.** No schema version change and no
database migration: a stored `source-cadence-v8` document keeps any
`delta_refresh` (`quarter_hour`, `hourly`, `off` or `times`),
`quick_refresh_times` and `kind: quick` rule rows, and still validates when
stored or carried unchanged into a new version (`valid_shape(stored=True)`).
Nothing schedules them: the scheduler, the seven-day preview, the cost
summary, the data age, the connection's "not checked" gap and the refresh
status all ignore them. A new or changed schedule saved with its rules may
contain only `kind: full` rows, with `delta_refresh: "off"` and no
`quick_refresh_times`. The settings page presents a
stored schedule without its quick rows (`refresh_rules.full_rules`); saving
the page with the schedule unchanged keeps the stored keys exactly as they
are, so stored quick rows may remain, ignored, while a changed schedule
drops them.

Whether a document has `refresh_rules` is part of its schedule for
the [data-age rule](../operations/spec.md#parishsoft-data-age-and-connection),
but their content is not: turning `skip_around_family_emails` on or off
does not start a new schedule run, and so never requests a
schedule-change catch-up. Nothing needs it to: the alarm already ignores
recorded skips, the skips recorded before the setting was turned off stay
"not due", and turning it on skips only slots decided from then on.
Whether the lists
are what the rules produce, and the quarter-hour rule for new times, are
checked by the settings form and the command line, which share one
validator (`source/refresh_rules.py`); a stored document is never
re-derived. The schedule's settings are listed once, in `CADENCE_SETTINGS`
(`accounts/source_cadence_schema.py`, the v8 validator); refresh timing is
not part of an integration key's scope (`NOT_KEY_SCOPE`,
`accounts/integration_selection.py`). The refresh causes are
`REFRESH_CAUSES` (`source/refresh_models.py`). A schedule-change catch-up
is held for a send by its cause `catch_up`, since its tick records the
nightly time like the nightly refresh's, which never waits.

No stored document is rewritten. A document without `refresh_rules` is an
existing schedule, and its slots are created exactly as before: the listed
full times, or a full refresh every UTC hour or quarter hour (its quick
setting is ignored since #1147); a parity test proves identical full slot
keys, due times and commands. The settings page shows such a schedule
converted to the equivalent rules, after filling the defaults
`cadence.refresh_settings` fills:

- listed full times (`full_refresh` `daily`): one "Full at" row for each,
  kept off-quarter-hour times included, with no rule inferred from them;
- `full_refresh` `hourly`: "Full every 60 minutes from 00:00 to 23:00";
  `quarter_hour`: "Full every 15 minutes from 00:00 to 23:45";
- no quick rule and no "Quick at" rows, whatever `delta_refresh` says;
- no skips, and **skip refreshes around Family emails** off, since the
  schedule never skips today.

Changing an unrelated part of the schedule therefore never drops a full
refresh that runs today without the Administrator seeing it: two kept full
times less than 15 minutes apart, which the old scheduler ran, show as a
spacing problem on their row for the Administrator to resolve (see
[the settings page](../admin-portal/spec.md#schedule-editor)). The page
writes the new keys only when the Administrator changes the schedule itself;
saving other settings keeps the stored keys as they are. When the schedule is
changed, what differs from the old one is said before saving:

- an hourly or quarter-hour full refresh becomes full times every 60 or 15
  minutes; today every such slot records the nightly time and is never held
  for a send, while as listed times each slot records its own time (a new
  slot identity, so the slot due at the switch may run once more) and every
  one but the nightly waits for a send;
- for a converted hourly or quarter-hour full refresh, the recorded
  nightly time becomes 00:00, the earliest full time, instead of the stored
  one;
- in a time zone whose offset is not a whole hour, hourly refreshes move
  from the UTC hour to the local hour;
- hourly and quarter-hour refreshes today fall on UTC boundaries, so on the
  day clocks go back the repeated local hour runs twice; as listed local
  times they run once, at the earlier instant, as
  [slots, identities and daylight saving](#slots-identities-and-daylight-saving)
  describes;
- turning on **skip refreshes around Family emails** starts skipping
  daytime refreshes inside each Family email's window, as
  [skipped around Family emails](#skipped-around-family-emails) describes.

### Quick updates removed

Quick updates (delta refreshes) were removed in
[#1147](https://github.com/epiphany40223/parishkit/issues/1147). A quick
update read ParishSoft's v2 Family changes feed, `families/change/list`
(FamilyChangeList), from a durable watermark and reloaded each changed
Family. That feed logs only a fixed set of Family-level contact and
registration fields, and in Production it returned an empty list for every
query (494 of 494,
[#465](https://github.com/epiphany40223/parishkit/issues/465)) while such
edits were made in ParishSoft; nothing records a fix. ParishSoft changes
therefore reach the application only through a full refresh, scheduled or
**Refresh now**.

Nothing creates a quick update now. The scheduler creates only full slots
(the latest due full time and the schedule-change catch-up), and
`request_refresh` refuses the cause `delta`. A configuration's quick
settings are kept but ignored, as
[stored schedule and upgrade](#stored-schedule-and-upgrade) describes.

A quick update left queued from before the upgrade is retired without
reading ParishSoft: the worker begins its attempt, rejects it at once and
links a full fallback through the existing `SourceRefreshFallback` edge
(reason `incomplete_delta`, or `no_base` when there is no current snapshot);
the quick update completes when that full refresh promotes. Before the
rejection its empty snapshot's cursor is set to the marker
`{"schema": "source-retired-v1"}` (the snapshot guard lets the live owner
change staging, so no migration is needed), and the
[data-age facts](../operations/spec.md#parishsoft-data-age-and-connection)
leave such a snapshot out, so the connection line never reads "Failing"
for it; historic rejected quick updates, which did call ParishSoft, still
count as failed attempts. The database
keeps its `delta` kind and cause, the `unchanged` snapshot state, the
`source_refresh_fallback` table and its guards, so historic rows stay valid
and still display: past quick updates, `unchanged` snapshots, tasks named
"Quick update" and their Activity log entries. Because the database still
accepts delta rows, quick updates could be added back later (see #1147's
"Re-adding later");
[#2087](https://github.com/epiphany40223/parishkit/issues/2087) asks
whether ParishSoft's 2025 change-list additions could replace full
re-reads.

#### Daytime refreshes wait for a bulk Family send

A [scheduled full refresh](#full-cycle) at any configured time other than
the nightly one (#465) competes with a Family send for the global
work-order lock (#440): its promotion and population rebuild slow the send.
So while an initial invitation or reminder is being sent, the scheduler
holds those daytime full slots and the schedule-change catch-up (it held
quick update slots too before #1147). "Held" here always
means "due, and run later as a catch-up"; "skipped" is kept for the
[recorded skips around Family emails](#skipped-around-family-emails), which
never run. A send is in progress
while at least 10 pieces of its work remain, counting messages pending (not
paused), waiting to retry or being submitted and preparation tasks queued,
running or waiting to retry, read from durable state with no lock taken.
A message counts only once its email is due.
Something waiting to retry counts only once its retry is due within 10
minutes, the cap of the ordinary retry schedule (#868). A message the mail
provider throttled waits 15 minutes to 12 hours between attempts, and one
held by a mailbox limit 15 minutes or an hour. A pending message counts the
same way when a sending limit (the provider's mailbox-wide limit, or the
deployment's own daily cap) put off its delivery task: the message stays
pending, but the task waits 15 minutes or more to try again. Nothing
competes for the lock during those waits, so ten throttled Families do not
hold daytime refreshes for the rest of the day, nor does a bulk send stopped
at the daily cap until the cap lifts.
A message whose delivery task failed for good before the mail service took
it does not count either
([#3734](https://github.com/epiphany40223/parishkit/issues/3734)): it stays
pending or waiting to retry, but nothing sends it until an Administrator
tries it again, and then it counts again. Ten such emails would otherwise
hold every daytime refresh, and a requested
[backup](../admin-portal/spec.md#take-a-backup-now), until someone settled them. A
message whose task is queued, running, waiting to retry or was abandoned by
a lost worker still counts, as does every preparation, so the start of a
large send is held as before.
While Production delivery is paused only messages count, so a paused send
keeps its refreshes.
The nightly full refresh, a legacy hourly or quarter-hour full refresh (see
[stored schedule and upgrade](#stored-schedule-and-upgrade)) and every
[manual request](#manual-request) still run.

A held slot creates no command, task or failure. Each scheduler loop decides
again, so the first loop after the hold ends creates the current slots'
refreshes, which catch up. The scheduler logs `source_refresh_held` at INFO
to the process log once per held slot, correlated to the slot's command
identity. For every held slot (a daytime full time or a `catch_up`), it
also writes one durable operational entry through the shared
operational-log writer, inside the slot's command correlation: the event
`source_refresh_held` at INFO with the task-free `schedule` context schema.
"Once per held slot" is per scheduler process, so a restart during a hold
writes another entry, which is harmless. The `source_refresh_held` entries
that refresh tasks already write durably for their own held retries (lease
contention, an activation in progress, a scope change) use the `task`
schema and say nothing about a send, so the health check filters on the
event **and** the `schedule` schema. The worker, which runs the health
check, needs a column grant to read that schema: `SELECT (schema)` on
`stewardship_operational_log`, added to the worker's grants registry
(`jobs/grants.py`) and applied by the upgrade's database-grants step, not a
migration. The entry reuses that existing event and schema, so the
operational log's event check needed no change. It is not CRITICAL, so it
opens no incident. For a
schedule that [skips refreshes around Family emails](#skipped-around-family-emails),
the scheduler also records the slot as held in the slot decision record;
other schedules record no slot decisions, so they keep exactly the
behavior described here.

Holding is bounded, and the bound is measured from the
[data-age alarm](../operations/spec.md#parishsoft-data-age-and-connection)'s
own point: the **overdue full slot**, as
[ParishSoft data age and connection](../operations/spec.md#parishsoft-data-age-and-connection)
defines it (it ignores recorded skips and due times before the schedule
took effect), and the alarm would sound the lateness margin after its due
time. While a send is in progress and scheduled refreshes are actually
being held, the alarm allows two hours
beyond that point. "Being held" is measured from the overdue full slot's due
time, not from when the newest full refresh was read: no scheduled refresh
was requested at or after the overdue slot's due time and before the resume
point, though scheduled refreshes ran within the last day. The
scheduler holds only until the resume point, `RESUME_LEAD` before the
allowance ends. `RESUME_LEAD` must leave room for a held full refresh to run
and promote under send load, and it stays 30 minutes because that was
measured (2026-10-26, v1.24.0 `main`, a synthetic 1,100-Family corpus,
nine runs): under launch-size send load the slowest full refresh promoted
in 14 seconds. That figure reflects lock contention only, because the
synthetic ParishSoft has no network latency. Projected onto the real
parish's 437-second idle full refresh, it is about 7 to 17 minutes (7 for
the measured extra lock waits alone, 17 if the old x2.3 slowdown from
issue #440 still applied), under the 20-minute bound. The results are in
[#653's measurement comment](https://github.com/epiphany40223/parishkit/issues/653#issuecomment-6430049201).
Raise it if a later measurement exceeds 20 minutes. A send that runs
longer than that gets its refreshes back, and a held daytime full refresh
then runs mid-send.

**The catch-up keeps the allowance.** When the hold ends, for any reason
(the send finished, fell below the minimum, was paused, or reached the
resume point), the first loop requests the catch-up full refresh for the
latest due full slot. From that request until the catch-up promotes or
fails, the allowance still applies, even though a scheduled refresh has now
been requested after the overdue slot's due time; it never extends past the
allowance's end. The health check is stateless, so it recognizes a catch-up
only from durable evidence that the scheduler held some full slot after the
overdue slot fell due, not only the slot the catch-up was created for. That
covers a send ending just before a loop, scheduler downtime across a full
time, a send ending while the resume-point catch-up runs, and a held
`catch_up` slot. The evidence is a `source_refresh_held` entry with the
`schedule` schema created at or after the overdue slot's due time, with no
scheduled full refresh requested between that due time and the entry. A
request in that span means the overdue slot was not held but ran, and is
late on its own account: with full refreshes at 08:00 and 08:15, an 08:00
refresh requested on time that hangs is not excused by a send that then
holds the 08:15 slot, and the alarm sounds at 08:30. No slot identity is
derived or matched, so a change of schedule, source scope or time zone
during the hold does not lose the evidence. A `held` full or `catch_up`
row of the slot decision record with a due instant in that span counts as
well. A task's own `source_refresh_held` entry (`task` schema) is
never evidence. A full refresh with no
evidence, such as an on-time refresh that hangs or one that waited for the
source lease, gets no allowance. Unlike the allowance during the send, the
catch-up rule does not require `family_send_active()`: the send has usually
ended by then. A catch-up that fails, or a scheduled full refresh
requested in the held span that never promotes, alarms without the
allowance. Without this rule a send ending before the resume point would
raise `source_stale` at once and keep it up for the full refresh's run of
about seven minutes; this rule covers the full catch-up, so no such gap
remains.

For example, take full refreshes at 08:00, 10:00 and 12:00, the default
margin, and a send that starts at 09:30 and is not inside a
[window](#skipped-around-family-emails) (say, the exclusion setting is off).
The 08:00 full refresh ran before the send. The 10:00 full refresh is held.
The overdue full slot is 10:00, so the alarm would sound at 10:30; nothing
was requested from 10:00 on, so the hold's allowance applies and the alarm
waits until 12:30, with the resume point at 12:00.

- If the send ends at 11:00, the next loop requests the latest due slot,
  the 10:00 full refresh, as the catch-up, so the allowance holds until it
  promotes about seven minutes later, and the alarm never sounds.
- If the send is still running at 12:00, the hold ends at the resume point.
  The latest due full slot is now 12:00, so the 12:00 full refresh runs
  mid-send as the catch-up and keeps the allowance until it promotes; the
  10:00 slot is never created.

The [automatic exclusions](#skipped-around-family-emails) are different: a
refresh skipped there is recorded and was never due, so it neither needs nor
uses this allowance, and it does not run later. Sending
never waits on source age: Family preparation requires only that the
population match the current source generation, which a held refresh leaves
unchanged.

#### Refreshes wait for go-live

> **Status:** built (`campaigns/go_live_sequencing.py`: the hold, its
> logging and the data-age shift); the Go live page's **Start go-live**
> begins attempt 1 since slice 3 of
> [#1585](https://github.com/epiphany40223/parishkit/issues/1585), and the
> pages say that refreshes are held since
> [#3793](https://github.com/epiphany40223/parishkit/issues/3793).

From the start of a go-live [attempt](../admin-portal/spec.md#go-live-page)
(**Start go-live**, or **Refresh and check again**) until its hold end, the
scheduler holds every scheduled ParishSoft refresh, the nightly one
included. Held means what it
means for a [bulk send](#daytime-refreshes-wait-for-a-bulk-family-send): the slot is due
and runs later as a catch-up, and it creates no command, task or failure. A
[manual request](#manual-request) still runs; like every promotion, it adds
any missing Family link ([go-live sequencing](#go-live-sequencing)).

The hold is derived from durable state, with no new flag: it is on while the
current Testing campaign has a ProductionTransitionRequest in a state that
owns the go-live gate, and its current attempt's **hold end** has not
passed. The hold end is the earlier of 60 minutes after the later of the
attempt's refresh promoting and Production-transition cleanup completing,
and 3 hours after the attempt started. The attempt's refresh is the first
full refresh that started at or after the attempt began; a later full
refresh does not restart the 60 minutes. Activation, cancellation or Stop
go-live ends the hold at once.

**Evidence and logging.** The hold's only evidence is the transition request
and its attempts. The scheduler logs `go_live_refresh_held` at INFO to the
process log once per held slot, correlated to the slot's command identity.
It never writes, reuses or filters on the bulk-send hold's durable
`source_refresh_held` entry with the `schedule` context, so the bulk-send
health rules cannot mistake a go-live for a send.

**What the pages say while held.** While the hold covers the next scheduled
full refresh, the refresh status states no time for it. System health's
[ParishSoft refresh panel](../admin-portal/spec.md#parishsoft-refresh-panel),
the ParishSoft page and the refresh page say "Next scheduled full refresh:
held while the site goes live, until TIME at the latest." instead, and a
failure notice says "(held while the site goes live, until TIME at the
latest)" where it names that time. TIME is the hold end as it stands at that
read, in the browser's time zone. The ParishSoft refresh tile's summary says
"Data as of TIME; scheduled refreshes held while the site goes live". The
hold covers the next refresh when one falls due between the hold's start and
its end (a slot that already fell due waits, and runs when the hold ends), or
when one that a send held still waits; that send's hold is then not named.
When the hold ends before the next refresh falls due, the pages show that
refresh's time and say nothing of the hold.

One function (`current_hold`) decides the hold for the pages and, through
`refreshes_held`, for the scheduler. The pages ask it at each read, so the
time returns by itself once the hold ends. The pages' own status statement
says whether a go-live is open, so only then does a page make further queries.
Home shows no next refresh. The [refresh schedule](#refresh-schedule) editor
and the calendar show the planned times, which the hold does not change.

**Health while held, and after.** While the hold is on, slots held by it do
not count toward
[ParishSoft data that is out of date](../operations/spec.md#parishsoft-data-age-and-connection),
so neither the alarm nor the pages say of them that the data is late or not
checked; the pages say that they are held, as above.
Refresh failures still alert as usual: a failed attempt refresh, a failed
manual refresh and a connection failure are reported as they are today.
When the hold ends, the first scheduler loop creates the current slots'
refreshes, which catch up, and held slots count again with the same
lateness margin as the bulk-send hold's allowance: the data is out of date
if no full refresh has promoted within `source_stale_seconds` after the hold
end. So a go-live can silence the alarm for at most 3 hours per attempt,
never for a day. A deployment whose campaign is live in Production never
holds a refresh this way.

### Full cycle

A scheduled full refresh runs at each full time of the
[refresh schedule](#refresh-schedule); the settings page's default, like a
document that names no schedule, is the nightly refresh at 02:00. A
scheduled full tick records the configured time it fell due at, and the
database's refresh-tick guard accepts only a listed time (#465). An existing
schedule saved before that form may still run a full refresh every UTC hour
or quarter hour. Whether the data counts as current follows from the full
times alone (see
[ParishSoft data age and connection](../operations/spec.md#parishsoft-data-age-and-connection)).
A held daytime full refresh still runs mid-send once the send outlasts the
[hold](#daytime-refreshes-wait-for-a-bulk-family-send). A full refresh also runs on
initial setup and manual request, and when a draft's data is
[needed again](#data-needed-again). Scheduled refreshes
never overlap: the mutation lease serializes execution and a waiting full load
absorbs later requests. System health's ParishSoft refresh panel, the
ParishSoft page and the manual refresh page show the last successful full refresh, a newer failed
one, whether one is running and when the next
scheduled full refresh is due (skipping any
[excluded window](#skipped-around-family-emails)) or that a
[go-live holds it](#refreshes-wait-for-go-live), with the data age and
connection wording that
[ParishSoft data age and connection](../operations/spec.md#parishsoft-data-age-and-connection)
defines. [Home](../admin-portal/spec.md#home-page) shows only how old the data
is. A failure notice links to the failed run's task
details, says that ParishSoft changes (new Families, status and Send No
Mail changes, Members, Ministry rosters, Ministries and giving among them)
wait for the next full refresh, and
disappears once a later full refresh succeeds. Admins who may change the
configuration also get a "Run a full refresh now" button on the ParishSoft
page, which submits the [manual refresh](../admin-portal/spec.md#manual-parishsoft-refresh). A scan that shifted between
pages (a record repeated from an earlier page, a total or row order that
changed mid-read, or a scan that ended short of or past its total) means
ParishSoft's data changed while that collection was being read. That one collection is first read again in place, whole and
from its first page (and probe), up to 3 times, after pauses of 2, 5 and 10
seconds ([#2910](https://github.com/epiphany40223/parishkit/issues/2910)).
Only a clean, complete read is kept: the rows of a shifted read are never
kept or merged with another read's. Each re-read logs a WARNING
`source_provider_failed` line in the process log whose `source_reread`
names the check that found the shift and the collection (the closed words
listed below) and says which re-read it is ("re-read n of 3"; closed words
and counts only), and a load that succeeds after any
re-read records them per collection in its load evidence (`shift_rereads`).
A load makes at most 10 re-reads in all (a collection's "of m" counts only
what that leaves) and never pauses past its time budget. Every re-read
counts against the load's request, byte and time bounds, so one collection
costs at most four times its pages, and a re-read that would pass the
request or byte bound (costed as the shifted read itself) is not started,
since passing either bound fails the load as invalid data, which is never
retried. When a collection is still shifting after its re-reads, or a
bound stops them, the same WARNING line carries `source_reread_stop`
instead, naming the check, the collection, the re-reads made and why they
stopped (`collection_cap`, `load_cap`, `requests`, `bytes` or `time`; a
time stop also logs the time limit and the elapsed seconds), and the
scan's own failure is retried within the bounded provider-failure
allowance rather than reported as invalid data. So are two kinds of skew
between collections read minutes apart, which are not re-read in place: a
record one collection names but an earlier
read never returned (a Member's Family, a roster's Member or Ministry, a
gift's Member or Family), and a gift or pledge that moved to another fund
between the reads of the two funds. So is a full load whose Member contact list looks cut short, which
is not re-read in place either. That
list reports no total to check its pages against, and ParishSoft
legitimately leaves some Members out of it (mostly inactive ones), so each
full load records how many Members it searched, how many contact records
the list returned and how many searched Members it left out. A Member left
out still gets a contact row from the contact fields on its own search row,
so only these recorded counts show a short list. The load is retried when
the count left out exceeds the last promoted full refresh's by more than 10
Members or 2% of the Members searched, whichever is larger; a list that lost
a whole 500-row page would be far past that. A full load with no
recorded count to compare with (a parish's first load, or the first
after this check was added) only records its counts, and a refresh run with a raised drop limit
accepts a larger rise and becomes the next baseline. A refusal logs these
counts, the baseline and the allowance at WARNING in the process log (counts
only), so an operator can tell a short read from a real change; see the
[ParishSoft outage runbook](../../../guides/stewardship-launch-runbooks.md#parishsoft-outage).
Each of these shifted reads is logged as `shifted_scan` with the check
that found it and the collection it was reading ([#2911](https://github.com/epiphany40223/parishkit/issues/2911)), closed
words in the failure context: `shift` is `repeated_identity` (a record
came back on two pages; one Ministry membership twice on one page is
[joined](../data/spec.md#doubled-ministry-memberships) instead),
`total_changed` (the collection's total moved
between pages), `order_discontinuous` (a row's position number was not
the next one), `count_mismatch` (the scan ended short of, or past, an
unchanged total), `contact_list_short`, `dangling_reference` (a record
naming one an earlier read never returned) or `giving_changed`, and
`collection` is the shared loader's name for the collection, such as
`families`, `members`, `ministry_roster` or `contributions`. A dangling
reference also names the record to look up in ParishSoft: `record_kind`
says what its numeric ParishSoft ID `record` is, a gift whose Family or
Member the lists lack (`contribution`, `pledge`: the gift's own ID; only
with a key that reaches several organizations, since with one such a
gift attaches to no Family instead,
[giving that names an unlisted Family](../data/spec.md#giving-that-names-an-unlisted-family)), a
Member whose Family they lack (`member`), a roster whose Ministry they
lack (`ministry`), a roster entry's Member they lack (`roster_member`) or
a No-reminders WorkGroup's Family they lack (`workgroup_family`, the lowest
such ID); only these closed words and a number, never a name. One that
persists through every retry is a record to correct in ParishSoft, such
as a roster entry for a removed Member, or, with a key that reaches
several organizations, a gift recorded to a deleted or merged Family,
not edits in progress;
the retries are unchanged. System logs says all of these in words, and
the worker's process log repeats them on a WARNING line carrying
`source_shift`. The pages that show such a run say plainly that
ParishSoft's data changed while it was being downloaded, and while it
waits to retry, which attempt comes next out of how many
([manual refresh](../admin-portal/spec.md#manual-parishsoft-refresh)),
except for a contact list cut short, which a lasting change can cause
too, and a dangling reference, which has its own words there.
So is a load that ran out of its time budget (900 seconds),
which is a slow provider, not bad data; each such stop is recorded in the
[timeout log](../operations/spec.md#observability-and-health)
([#834](https://github.com/epiphany40223/parishkit/issues/834)).
Malformed records, and loads past their request or byte bounds (10,000
requests, 128 MiB), stay invalid. The provider-failure allowance is five of the
run's claims that began a ParishSoft read (each records a refresh attempt
before its first request), live and in recovery after a lost worker. A claim
held for the source lease or a configuration activation before any read
therefore does not use it up
([#386](https://github.com/epiphany40223/parishkit/issues/386)); a failure
on a claim that never began a read keeps counting every claim of the run, so
a failure that recurs before any read still ends. An explicit retry starts a
new run with a fresh allowance. It uses shared
`load_families_and_members` with active/inactive data sufficient for transition
recognition. Giving detail is limited to the commitment period (pledges only)
and the comparison period
([Commitment period](../data/spec.md#commitment-period)) of the sole current
campaign while it is `draft`, `scheduled`, `active`, or
`closed`. A closed campaign therefore continues receiving current giving data
through reconciliation and cannot be displaced by successor preparation;
single-campaign sequencing prohibits a successor until archive. Archived and
older campaigns read their immutable retained snapshots and never expand the
nightly source window.

Every refresh also reads the campaign's
[No-reminders WorkGroup](#family-invitations-and-reminders) when the campaign
names one (#861): one paged list of the Family WorkGroups, then the members of
only the WorkGroup with that name (matched ignoring case and surrounding
spaces), recorded in the snapshot's load evidence. A refresh with no campaign,
an archived one, or no name set reads nothing. A name that matches no
WorkGroup is recorded as not found, excludes nobody, logs a `task_started`
WARNING with the failure category `reminder_workgroup_missing` (never the
name), and shows a notice on
[System health](../admin-portal/spec.md#system-health-page). Refreshes held
for a bulk send read nothing until they run.

Last of all, every full load (first setup's too) reads ParishSoft's
contribution summary for each Family's Registration date
([#3306](https://github.com/epiphany40223/parishkit/issues/3306);
[API analysis](../../../parishsoft-api-analysis.md#4-what-parishkit-uses-today-vs-what-is-available)):

- Each page is cut to the Family DUID and the date, with the row's
  organization and the total that check the read, as soon as it arrives. No
  giving figure, name or address from it is held, stored or logged.
- The date is stored with the Family's record as a calendar date. An empty
  value, year 1 and January 1, 1900 mean no date, and a Family without a date
  stores nothing, so a date that did not change makes no new version of the
  record. The first refresh after the upgrade changes the record of every
  Family that has one.
- A Family the answer does not name, or names with an unreadable date, keeps
  the date it had. With a key that reaches several organizations, another
  organization's rows are dropped.
- The read is optional. A request that fails, a repeated page, a total that
  changes or is not reached, more than 200 pages, or an answer without a
  single date keeps every known date, and logs a `task_started` WARNING with
  the failure category `registration_dates_unread` and the last error's type.
  The refresh goes on. When the load's own time bound stopped the read, the
  log also has its
  [timeout entry](../operations/spec.md#observability-and-health). Lost
  ownership or changed scope stops it as in any other read.

The cycle:

1. Validates the expected ParishSoft organization without cache: the key
   must reach the configured organization, and may reach others too, whose
   records are then dropped as
   [ParishSoft organization scope](../data/spec.md#parishsoft-organization-scope)
   describes.
2. Loads source collections into staging with bounded shared retries.
3. Normalizes IDs/dates/emails/relationships and validates referential
   integrity, uniqueness, pagination completeness, and plausible counts.
4. Compares each core record count with its largest value over the recent
   full snapshots: the last successful full snapshot and every other full
   promoted in the 7 days before this load. It compares each derived
   eligibility count (portal-eligible and email-eligible Families, Families
   with an active head, and contacts with a valid email) with its largest
   value over those snapshots and the current snapshot. Both use the same
   drop threshold (25% by default). Every record can stay while the fields
   eligibility depends on disappear, so both are checked. The recent full
   snapshots bound the loss accumulated over several full refreshes that each
   drop just under the threshold. The Portal-eligible, email-eligible and active-head counts are compared only with snapshots recorded under the same [campaign Families rule](../data/spec.md#campaign-families) (#1393), so a new campaign's first load, whose count the Administrator approved, starts their trend again. A full
   refresh accepted past the threshold by the operator's raised threshold
   starts this trend again: older full snapshots are not compared with after
   it. One accepted by an Administrator's
   [one-time acceptance](../admin-portal/spec.md#accept-a-large-parishsoft-change-once)
   starts it again only for the counts that failed; every other count keeps
   its history. Any count falling to zero is
   refused, even from one or two. An operator accepts a known large change
   for one refresh by raising the threshold, as the
   [launch runbook](../../../guides/stewardship-launch-runbooks.md#accepting-a-large-parishsoft-change)
   describes. Every count is checked before the load is refused, and the
   refused attempt records all of them, failing or not, with their before
   and after values and the limit
   ([accept a large ParishSoft change once](../admin-portal/spec.md#accept-a-large-parishsoft-change-once),
   ADM-13). The refusal's log line names the first count that fell and its
   before and after values, never record data.
5. Builds derived eligibility, roster, giving, and reconciliation data.
6. Promotes all staged data atomically as defined by the
   [data specification](../data/spec.md#source-snapshot).
7. Records counts and duration and releases the lease.

Unexpected empty/large-loss data fails closed and emits CRITICAL rather than
making it current. A smaller loss of Families goes through, and the
Administrators [are told](#families-lost-in-a-refresh). A load failure preserves the prior truth. Cache entries are
tenant scoped and cannot substitute for the explicit uncached organization
guard.

### Data needed again

A refresh reads the data for one scope: the tenant and the campaign's window (its
giving periods and its Families rule). A change of scope, such as switching
Financial stewardship off, makes the scheduler request the current full slot for
the new scope at once, and cancel a waiting refresh for the old one. Nothing else
cancels a refresh. Each slot is requested once for each scope, so a draft that
goes back to its earlier scope the same day has no slot left to request
([#4198](https://github.com/epiphany40223/parishkit/issues/4198)). The scheduler
then requests that scope once more (`source/superseding.py`,
`refresh_to_repeat`), only while all of these hold:

- the current campaign is a draft, the only state whose scope can change and
  change back;
- the data in use was read for another scope, or there is none;
- every current slot has had its refresh, and neither a
  [go-live](#refreshes-wait-for-go-live) nor a
  [bulk send](#daytime-refreshes-wait-for-a-bulk-family-send) holds refreshes;
- no refresh for the needed scope waits or runs; and
- the newest one for it was cancelled, or succeeded and its data was replaced
  since by a refresh for another scope.

A refresh that failed, or that the drop check refused, is not repeated this way:
the next slot or a [manual request](#manual-request) reads the data. The request's
command ID is derived from the newest one's, so each request is repeated at most
once, whatever the clock says and however many schedulers run in turn. (After the
clock was set back, an earlier request can look newer than one that failed, and
gets its one repeat.) Its cause is
`initial` and it has no tick, so it counts as no scheduled refresh in the data-age
and hold rules.

### Manual request

An Admin manual request queues one full refresh after any active poll. Multiple
requests coalesce. The Admin status view identifies who requested it and every
phase. Manual does not bypass validation, retry, lock, or atomic promotion.

## Family invitations and reminders

When the current campaign has a banner (see
[campaign images](../admin-portal/spec.md#parish-and-integration-configuration))
and the email does not hide it, the HTML part of each initial, reminder and
receipt email opens with it (after any Testing notice), sized at most 600 pixels wide and loaded from the public
HTTPS origin with the campaign name as its text alternative. The banner is
server-built markup; parish-authored email content admits only
[hosted images](../hosted-files/spec.md#inline-images) through file
placeholders, and the plain-text part carries no banner.

At each configured schedule, the scheduler considers the current [campaign Families](../data/spec.md#campaign-families).
One personalized message is due only when:

- the campaign is open and the global mode matches the occurrence's mode;
- the Family is currently eligible for mail;
- it has no effective live submission for live mail; and
- that Family/schedule occurrence has not succeeded.

A Family's ParishSoft `sendNoMail` flag, and its answer to the form's email
opt-out, are not among these conditions. They are about regular parish
emails, such as the weekly bulletin, so the invitation and reminders still go
to a Family that has opted out (Administrator, 2026-12-15,
[#3273](https://github.com/epiphany40223/parishkit/issues/3273); [what the
flag means](../data/spec.md#proposed-changes)).

An occurrence is materialized for every otherwise qualifying Family. At
execution, an Email-deliverable Family has at least one unsuppressed valid email
among active `get_family_heads()` Members and may receive an outbox row. A
Family without one receives no outbox row; its occurrence terminates as
`skipped` with the non-error reason `no_deliverable_recipient`. Permanent
refusals therefore cannot create empty-recipient messages or systemic-provider
failures, while the skipped occurrence preserves reporting and recovery state.

A campaign may name a No-reminders WorkGroup: a ParishSoft Family WorkGroup whose
Families get no Reminders (#861; the setting is the campaign's
[`reminder_workgroup`](../data/spec.md) value, edited on the Admin portal's
[No-reminders WorkGroup](../admin-portal/spec.md#parish-and-integration-configuration)
page). Planning (`plan_family`) treats such a Family's reminders as their own
group and skips each one as it falls due, or as it is planned ahead in the
lead window, with the reason `workgroup_excluded` (a response, a closed
campaign or ineligibility is still named first); none is sent and none
coalesces into the invitation. Everything else is unchanged: the invitation,
receipts and confirmations still go out, the Family keeps its portal access,
code and link, its eligibility flags do not change, and it stays in every
count and report. Membership comes from the current snapshot's recorded read
(see the [full cycle](#full-cycle)), which a refresh records for the name
set when it ran. Clearing the setting stops every exclusion at once. A new
name applies from the next refresh that reads it; until then a rename keeps
excluding the Families the recorded read found for the previous name
([#1305](https://github.com/epiphany40223/parishkit/issues/1305)), so a
corrected spelling or next year's WorkGroup never sends a Reminder to every
Family meant to be skipped (the safer failure for duplicate or staff
records), and a snapshot with no recorded read (no name was set when it was
read) excludes nobody, so the first name set applies from the next refresh.
A clear followed by a new name before any refresh therefore excludes the
recorded read's Families again until that refresh. A refresh that finds no
Family WorkGroup by the name set (a misspelled rename, or a WorkGroup
deleted in ParishSoft) records it as not found but keeps the Families the
snapshot before it applied (`source.workgroups.keep_when_missing`), so a
typo is never a Reminder to every Family meant to be skipped; the page and
System health show the missing name until a refresh finds it, and the set
it then reads replaces the kept one. A WorkGroup that is found but has no
members excludes nobody, as the Administrator intends. The recorded read
belongs to the snapshot, not to a campaign: when another campaign becomes
current and names any WorkGroup, the previous campaign's recorded Families
stay skipped until its first refresh reads its name (fewer Reminders,
briefly, never more), and a campaign that names none skips nobody. One
definition, `source.workgroups.applied_evidence`, gives every Python reader
this set. The scheduler plans every Family at each reminder's lead-window start
and due time, and the mail dispatcher plans the Family again just before
sending, so a reminder prepared ahead for a Family that joined the WorkGroup
afterwards is skipped and its unsent email cancelled with the same reason;
emailed codes and links are never touched. Activation catch-up does not apply
the WorkGroup (its SQL proof admits only the established skip reasons); a
reminder it selects is skipped when it is dispatched. The paused-delivery
resume plan (the `stewardship_delivery_family_recovery` view, behind both the
resume preview's counts and `stewardship_delivery_recover_families_v1`) reads
the same recorded membership under the same rule (frozen migration 0099
dropped the name comparison it had, #1305) and skips a WorkGroup
Family's due reminders as `workgroup_excluded`, in the same order of reasons
([#866](https://github.com/epiphany40223/parishkit/issues/866)). The preview
counts them as skipped, confirming the resume writes them so, and none
coalesces into the Family's due invitation, which is still selected and sent.
The Mail queue's
[Family send progress](../admin-portal/spec.md#family-send-progress) panel
counts these skips separately ("Skipped: No-reminders WorkGroup"), never as owed
or remaining, and the Family's
[Timeline](../reports/spec.md#timeline) names them.

### The count of Families responded

`{{ families_responded }}` in an invitation or reminder
([#3261](https://github.com/epiphany40223/parishkit/issues/3261); what it
counts is in the
[data spec](../data/spec.md#content-and-email-templates)) is one number for a
whole send, although each email is rendered on its own: when it is prepared,
and again under the work-order lock just before each attempt to send it. No
email's values are stored, so the number is not either. It is counted as of
one instant (`jobs/family_mail_counts.py`): the send's due time (its schedule
revision's) or, when later, when the send's first email was planned (its first
occurrence created), as after an activation past the due time. A send is one
revision of one schedule in one mode and Production cycle, as Family email
history counts it. Planning goes on while mail is paused, so a send paused at
its due time keeps that instant, and its number, however late it resumes.

The count at that instant cannot change, but for the two cases below: it reads
each Family's membership from the append-only eligibility history and its
answers from their immutable submission instants, and every response and
ParishSoft refresh commits under the same lock the sent render holds. A later
response, a Family that leaves, a retry, a pause and a worker restart
therefore all leave the number as it was. An email prepared before its due
time holds a draft number, which the render that is sent replaces. Moving or
editing a schedule, or sending a stopped send to the rest, makes a new send
with a number of its own. A chosen-Family test counts as of the request that
made it. Only an email that uses the placeholder runs the count's queries.

Two rare cases are accepted rather than prevented:

- **A go-live cancelled before its Testing cleanup ran.** The next rehearsal
  prepares the earlier one's unsent emails again, and their send keeps the
  earlier rehearsal's instant. No answer of the new rehearsal was given by
  then, so those Testing emails show 0. Testing mail only.
- **A restored backup** taken before a send's instant has lost the answers and
  eligibility changes made between the two, so the emails sent after the
  restore can show another number than those sent before it.

### What a refusal of an address means

The provider can answer a recipient's address (`RCPT`) with a permanent
refusal (5xx) for reasons that say nothing about the address
([#3747](https://github.com/epiphany40223/parishkit/issues/3747)). Google
documents its codes but not the step each comes at. So
`smtp_replies.permanent_refusal` reads the enhanced status code
([RFC 3463](https://www.rfc-editor.org/rfc/rfc3463)) that starts a reply
line, or, when none does, one later in the text. It reads the wording only
where one code has two meanings or there is no code, and finds a phrase that
is folded over two lines:

| The 5xx speaks of | Recognized by | Result | Who is told |
| --- | --- | --- | --- |
| the address | 5.1.1 to 5.1.4, 5.1.6, 5.1.10, 5.2.1, 5.2.2 or 5.2.4; a vague code (5.1.0, 5.2.0, 5.4.1, 5.5.0) whose text says that the recipient is unknown or rejected; or a plain 550, 551 or 553 with no enhanced code, unless its text speaks of spam or a policy | that address is set aside | Refused addresses lists it, and Sent mail marks the email |
| a limit | 5.4.5, or the wording of the relay's daily limit for the whole organization (5.7.1) | the email waits and all mail is held, as at any [sending limit](#bulk-family-send) | System health and the notes on Sent mail and Mail queue |
| a limit that may be this email's alone | the words "rate limited", as in `550 5.7.1 This email has been rate limited` ([#4093](https://github.com/epiphany40223/parishkit/issues/4093)) | this email waits, as at a [rate limit in reply to its data](#bulk-family-send), and other mail goes on until three Families met such a limit | the notes on Sent mail and Mail queue |
| the sender | the relay's "Mail relay denied", "Invalid credentials for relay" or "Email sending denied" | all sending halts, as for any [relay refusal](#sending-through-the-workspace-smtp-relay) | the CRITICAL `mail_provider_failed` incident |
| anything else | every other code: a policy (5.7.x), the sender's address (5.1.7, 5.1.8), the system, the protocol or the message; any other plain 5xx; a mailbox receiving too much mail; or lines whose codes disagree | the address is refused for now, exactly as by a 4xx | the email's page on Sent mail says "refused for now"; while the email waits, the [note on Sent mail and Mail queue](../admin-portal/spec.md#sending-limit-note) counts it |

A plain 552 is in the last class.
[RFC 5321](https://www.rfc-editor.org/rfc/rfc5321) gives it to a full
mailbox, but also to an email that is too large, and asks senders to take it
as temporary when it means too many recipients. An unknown recipient that a
provider words as a policy (such as `5.7.1 Recipient not found`), or gives
another code (`5.0.0`, `5.4.4`), is in the last class too: the address is
then tried again in vain, and no good address is lost.

The last class neither sets an address aside nor halts, because a
recipient's own domain may refuse by policy for that one address. The
Family's other addresses still get the email, once. For an invitation or
reminder, the refused address is tried again as
[below](#addresses-refused-for-now). An email whose every address was refused
so is tried five times over about 17 hours, and then shows as Failed on Sent
mail. A failed email that somebody
[sends again](../admin-portal/spec.md#resolution-questions) gets its full
number of tries again, here once more over about 17 hours
([#3750](https://github.com/epiphany40223/parishkit/issues/3750)): only the
tries since then count, and its attempt history keeps them all. Until a
failed invitation is sent again, its Family gets no reminder. If one address
is bad and the other only refused for now, the first new try comes after 30
seconds (10 minutes for an email sent again after five tries). Alerts and
leader emails keep their quicker five tries. A test to chosen Families or of
a report email that a policy refuses fails at once when no address took it,
so that whoever sent it sees the refusal. An email that another address took stays Delivered, and
only its own page says that this address was refused. One such email raises no
alert; the same for one Family after another
[halts sending](#when-the-provider-keeps-refusing-the-emails).

The address follow-ups, receipts, report emails, leader emails, alerts and
the local mail catcher use the same reading. In Testing the answer is about
the Testing recipient, so no address is ever set aside. Any refusal of the
[mail redirect](../local-environment/spec.md#safety-guarantees)'s address
halts, except a limit.

### When the provider keeps refusing the emails

A refusal can speak of the email or its sender: the text is taken for spam,
say, or a policy is against the sender. One is that email's own trouble. The
same for three different Families in a row, with no email accepted in
between, is a wall that waiting won't move. It halts Family mail and raises
the CRITICAL `mail_provider_failed` alert, as a refused configuration does
([#3744](https://github.com/epiphany40223/parishkit/issues/3744)).

**The rule.** Sending halts when the emails of three different Families, each
refused for the first time, were handed over within the last hour, after the
last accepted Family or report email and after the last halt.

**What counts** (`smtp_replies.message_refusal`), when no address took the
email:

- a 5xx in answer to the data, or in answer to an address when it is in the
  last class [above](#what-a-refusal-of-an-address-means), also while the
  email is only refused for now;
- not when it may speak of this one recipient: a code of the address, the
  mailbox or the way there (5.1.x except the sender's 5.1.7 and 5.1.8, 5.2.x,
  5.4.x), words for an unknown recipient or a busy mailbox, or, in answer to
  an address, a plain 550 to 553 with no word of spam or a policy. The 5.2.x
  include 5.2.3, an email longer than this mailbox's own limit; one too long
  for the mail service itself is 5.3.4, which counts.

**What neither counts nor ends a row:** a limit, also one with a
permanent-looking code (`550 5.7.1 This email has been rate limited`), any
temporary reply (4xx), an outage, a bad address and an uncertain outcome. A
content refusal that the provider words as temporary (`421 4.7.0`) therefore
only waits.

**Which emails.** Those that the Family mail senders send, for one provider
identity (the sender's settings and key), in Testing and Production alike:

| Email | Counts | Ends a row when accepted | Held by the halt |
| --- | --- | --- | --- |
| Invitations, reminders, confirmations and tests to chosen Families | yes, by Family | yes | yes |
| Report emails and their tests | no | yes | yes |
| Address follow-ups | no | no | yes |
| Leader emails, alerts and security notices | no | no | no: their senders have their own pauses |

One Family counts once, and only the first refusal of an email counts:

- An email refused for now is
  [tried again for about 17 hours](#what-a-refusal-of-an-address-means). Once a
  good send is over, the few emails refused in it are all that is left, so
  their later tries come one after another, most likely at night. They say
  nothing new, and must not halt the confirmations and reminders of everybody
  else. A real wall also refuses emails never refused before.
- An email that somebody sends again by hand is the same message, so its next
  refusal isn't a first one either. Those who send again the handful that
  failed see the result on Sent mail.

The hour keeps refusals of another day, or of a rehearsal, out of a row. So on
a quiet day a wall may halt nothing, when it meets fewer than three Families
in an hour: their emails then show on Sent mail and Mail queue, without an
alert.

**How the row is counted** (`jobs/refused_row.py`). Both mail senders store
every outcome under the work-order lock, so the row is counted there, from
the stored outcomes of both, as a refusal is stored. An error in the counting
is logged; the refusal is then stored as any other, and halts nothing. A batch
stores its outcomes after its last send, so their exact order between the
senders isn't known, and doubt never halts. A refusal
counts only if its email was handed over after the last accepted one was
stored, and if it was itself stored before any email still being sent was
handed over. A batch also stops at its third Family refused in a row, and
releases the rest unsent, with no try spent. A send that meets the wall from
its start loses three emails with one sender and about six with two; one that
meets it halfway loses about ten. An accepted email always ends the row, so a
send in which others are accepted goes on. A halt by mistake would take three
different Families first refused by policy within an hour, by either sender,
with nothing accepted in between: possible on a day with only a few emails.

**What is stored.** Only the reply's code: two numbers in the refusal's
[send statistics](#send-statistics), and the code again in the halt's
[identity](../admin-portal/spec.md#clear-a-halted-mail-sender), from which
System health reads it. The provider's words are never stored or logged. The
email that completes the row is stored as Failed (`smtp_systemic`), which
raises the alert.

**When the alert ends.** This holds for every halt of Family mail, whatever
fault began it ([#3866](https://github.com/epiphany40223/parishkit/issues/3866)).
The alert about the halt, a leader email or a security notice has a sender of
its own, so the provider may well accept it while Family mail stays halted. The
`mail_provider_unavailable` incident therefore stays open:

- while a mail sender [reports itself halted](../admin-portal/spec.md#service-status-records),
  or one that runs has not reported since the halt;
- until a Family or report email that was handed over after the halt is
  accepted. No other email ends it, accepted or refused, also after a change
  of the sender's settings.

| Case | What happens |
| --- | --- |
| The mail worker restarts | The halt is lifted, but not the alert: it ends at the next accepted Family or report email. The old process's last report counts for three minutes at most. |
| The halt is cleared and no email waits | The alert stays open until the next Family or report email is accepted: a confirmation, a scheduled report email, or a test that somebody sends. It sends nothing more meanwhile. A test is refused while mail is paused and for an archived campaign, so after the last email of a campaign the alert can stay open until the next campaign's first test. |
| Sending halts again while the alert is open | The halt counts in the same incident, and the alert goes out again: at once if the [repeat gap](#critical-errors-and-notification) since its last notice is over, or else within about a minute of its end, if sending is still halted then |
| A leader email, an alert or a security notice failed, with no halt of Family mail | Resolves on [any healthy result](../../../guides/stewardship-mail-health.md) |
| An outage | The same: it is a pause, not a halt |

An accepted address follow-up doesn't end the alert, as it doesn't end a row.

**A further halt.** Most conditions are observed again and again, and repeat
then. A halt isn't: halted senders send nothing, so a halt within the repeat
gap would never be told of. While the incident is open the operational
collector therefore looks every minute for a halt later than the incident's
last notice, and once the gap is over observes it again
(`mail_health.repeat_for_a_further_halt`), which sends the notice and adds one
to the incident's count. That notice is later than the halt, so one halt sends
at most one, and none is sent once a sender has reported that the halt is
over. If the other sender's email, on its way at the halt, meets the fault only
after the notice, that counts as a later halt. The gap itself is unchanged, 15
minutes at first and growing with each notice, up to a day, so a fault that
comes back after each clear sends no more alerts than any other.

**After the cause is changed** and an Administrator clears the halt, nothing
goes out twice, since a refused email was never accepted:

- A changed text on Pages and emails makes a new revision of the schedule. It
  cancels the old emails that wait and plans every Family again that is still
  due that invitation or reminder, the failed ones included. They get the new
  text by themselves. Send again on an old failed email is refused.
- Without a new text (the sender's settings were at fault), the emails that
  wait go by themselves, each at its own next try, and the failed ones need
  Send again on Sent mail.
- A failed confirmation needs Send again. A failed test is never sent again;
  whoever sent it sends another.

The refusals that led to a halt are used up by it. If nothing was changed,
three more Families must be refused before sending halts again, which costs
about as many emails as the first time; one refusal never does it, also not
while the other sender still waits for an answer. A restart of the mail worker,
which also clears a halt, starts a new row in the same way, and so do a new key
or new sender settings that change the provider identity.

### Addresses refused for now

One email goes to all of a Family's addresses at once, and the provider may
accept it while refusing some addresses only for now (an SMTP 4xx reply at
RCPT, or a 5xx that
[doesn't speak of the address](#what-a-refusal-of-an-address-means)). The
email is then delivered and is never prepared, rendered or sent again
([#806](https://github.com/epiphany40223/parishkit/issues/806)).
Instead, for a Production invitation or reminder, the transaction that
records the acceptance opens a follow-up for exactly that attempt's
refused-for-now addresses (see `AddressRetry` in the
[data specification](../data/spec.md#job-outbox-and-audit-records)),
with its own `family_address_retry` task, run by mail dispatch. A follow-up
that cannot be opened is logged and never undoes the acceptance. Receipts
and Testing mail are not followed up.

The follow-up sends the very same email: the original rendering, with the
Family's code and link read through the copied sealed reference, and the
same Message-ID; only the envelope and the To: header name just the
addresses still to send. Nothing is rendered again and no credential is
created, rotated or revoked.

It sends only where the message itself could be sent (the live check of
Family dispatch, and what planning skips an unsent email for). That is
checked under its claim before each try, and again under the work-order lock
in the transaction that commits "submitting", so an answer or a stop that
arrives in between counts. The SQL guard checks it there too, except for the
three endings of #4136 below. One check of the live check is left out on
purpose, the schedule's revision: a changed text or time alone doesn't end a
follow-up, since the second address gets the same email as the first.

- It waits, without counting a try, during a restore review, a delivery
  pause, a go-live gate, a purge (an unreleased campaign work gate), source
  reconciliation or another email to the Family whose provider outcome is
  unresolved, and for the mail circuit's pause or stop and the daily cap.
- It ends `cancelled`, unsent, when the campaign is no longer the current
  open Production one or its production cycle changed; when the Family's
  token generation or link epoch changed or its token is gone (it never
  sends a link that no longer works); when the Family has left the campaign
  or is not deliverable, or an address still to send is no longer one of its
  current, unrefused addresses; when a later invitation or reminder to the
  Family has been accepted since (superseded); and when it was restored
  from a backup.
- It also ends `cancelled`, unsent, once the email is moot
  ([#4136](https://github.com/epiphany40223/parishkit/issues/4136)), by the
  predicates and with the reasons that planning and dispatch use for an email
  not sent yet: `send_stopped` when an Administrator
  [stopped the send](#stopping-a-family-send), or stopped the same schedule
  after the email was accepted, with its text or time changed in between (a
  stop from before the acceptance doesn't count: the email is then one that
  [Send to the rest](../admin-portal/spec.md#send-to-the-rest) sent);
  `family_responded` when the
  Family has answered, online or on paper, for an invitation as for a
  reminder; and `workgroup_excluded` when a reminder's Family is in the
  No-reminders WorkGroup, which never ends an invitation's follow-up. A
  delivery pause or an unsettled email to the Family doesn't put these off; a
  restore review does. The address that took the email keeps it, and the
  email stays delivered.

A restore keeps the Family's credentials (see
[operations](../operations/spec.md#restore)), and the restore review's
holds cover only undelivered messages, so a follow-up that was waiting
in the backup may have been sent after that backup was taken: any
follow-up created at or before the runtime's `restore_activated_at` is
never sent again.

"Submitting" commits before any SMTP, and the envelope is exactly the
addresses still to send, which only shrink: an address that accepted the
email, in the original attempt or a follow-up, never receives it again. An
accepted address leaves the follow-up, an address refused permanently is
set aside, and an address refused for now stays. In the transaction that
records the outcome, an address refused permanently also becomes a
recipient refusal of the accepted attempt, exactly as that attempt's own
permanent refusal would: later email to the Family leaves it out until it
is cleared or ParishSoft's address changes, and Sent mail and Refused
addresses show it against that email. A refusal that cannot be recorded
never loses the outcome: the recording runs in a savepoint, and its failure
is logged at ERROR and leaves one durable CRITICAL
`retry_refusal_unrecorded` operational entry (#1201) that names only the
email (`message_id`), the failure category and how many addresses were not
set aside. Mail dispatch writes it with a plain INSERT, the one CRITICAL
entry its login may write, and if that write fails too the outcome still
stands. The entry follows the
[critical error and notification](#critical-errors-and-notification) path
and is listed on System health until acknowledged (see
[System health page](../admin-portal/spec.md#system-health-page)). Such an
address stays one of the Family's recipients until a later email is refused
there or an Administrator reports it as bounced. An uncertain outcome, or a worker lost
after "submitting" whose provider deadline has passed, ends it `unknown`
and it is never retried.

A lasting fault that a follow-up meets
[halts all Family mail](#when-the-provider-keeps-refusing-the-emails), as any
Family email's does, but a follow-up stores no outbox event, from which the
`mail_provider_failed` entry is written for those. It ends with the reason
`family_mail_halted` instead, and a trigger on that end
(`stewardship_follow_up_halt_log_v1`,
[#3868](https://github.com/epiphany40223/parishkit/issues/3868)) writes the
same entry in the same transaction, naming the email and the follow-up's task.
A follow-up ends once, so it writes at most one entry; every other end writes
none. If the entry can't be written, the end isn't stored either: a halt never
goes unrecorded.
From there the halt is like any other: System logs and the critical-problems
banner show it, the operational collector opens or counts in the
`mail_provider_unavailable` incident from it once, and Clear the halt
acknowledges it. Mail dispatch still may not write such an entry itself.

The accepted attempt counts as these addresses' first, so the follow-up
continues the message's own per-address throttle schedule: its first try
15 minutes after the acceptance, then 1 hour, 4 hours and 12 hours later,
four counted tries in all (about 17 hours), and never more than 7 days
after the acceptance. Sending limits and provider outages do not count a
try; a limit or outage it meets also holds other Family mail, as for any
message.

Its tries are not added to the 24-hour send count. The addresses it sends
to were already counted with the message's routed recipients when the
message was sent, so a try within 24 hours of the message is already in
that count, and each try must fit under the bulk limit (9,550 recipients
a day, as invitations and reminders do). A try that holds push past 24
hours after the message goes uncounted in Stewardship's 24-hour total,
though Google still counts it, and Google also counts every try as a new
message. Such tries are few, a handful of addresses, and the 250 the daily
limit leaves under the relay's 10,000 covers them; nothing enforces it.

### Family schedule sweep

The scheduler plans a Family again only when something its plan reads may
have changed, or when the campaign clock reaches a time that may change the
answer ([#640](https://github.com/epiphany40223/parishkit/issues/640)).
At most every 15 seconds it reads two fingerprints, without the work-order
lock and with the scheduler's existing grants:

- **Campaign-wide:** the runtime row's version (mode, configuration, current
  campaign, restore review), the campaign's version (state, pause, production
  cycle, configuration), the credential row's go-live gate and rehearsal
  pointer, rehearsal epochs, work gates, unfinished catch-up demands, and every
  schedule definition's version (a new revision moves it). A change queues
  every Family.
- **Clock edges:** the configuration's start and end, each current invitation
  and reminder revision's due time and, in Production, each reminder's
  [lead-window](#preparing-ahead-of-the-due-time) start. When the campaign
  clock reaches the next edge, every Family is queued. Edges are absolute
  instants on the same campaign clock planning uses, so a daylight-saving
  change neither skips nor repeats one. The campaign clock only moves
  forward in a deployment; a test that moves it back past an edge needs a
  new scheduler producer before that edge wakes the sweep again.
- **Per Family:** the Family row's planning columns (active, email eligible,
  email deliverable, effective response), its eligibility history, its
  responses, the count and version sum of its occurrences and restore holds,
  and the count of its fulfillments. A change queues that Family alone. A
  response, an eligibility or deliverability change from a source promotion,
  and an occurrence moving through preparation or delivery land here. A
  promotion that rewrites the row without changing these columns does not
  queue it.

These are the inputs the scheduler can see changing, not proof that a plan
will change: a queued Family is planned in full, and planning may find
nothing to do. Every mutable row's version rises by one on each update, so a
count plus a version sum sees every insert and update. Fulfillments,
eligibility history and responses are append-only, so their counts suffice.
Every Family is also queued once an hour, as a safety net for any input the
fingerprints miss, and when the scheduler starts, a new campaign becomes
current, or a held Testing gate reopens. Traversal state is memory only; a
restart plans every Family once, as before, so it needs no durable cursor. A
fingerprint read before planning that differs afterward queues the Family
again, so a change that lands while it is planned is not lost.

A Family queued alone goes to the front of the queue, so a change made only by
others (a response, a source change) is planned within about 15 seconds plus
one page, even during a full pass. A Family planned since the previous check
goes to the back instead, since its own planning may have moved it, so its
change does not jump ahead of Families not yet planned. Such a Family, for
example one planned just before its response, can wait behind a full pass
still under way, as can a due time. A full pass's Families go behind anything
already queued, starting after the last Family planned, so a pass that is
queued again while under way still reaches its end. Planning is unchanged and
recomputes everything under the lock; the SQL guards stay authoritative.

A Family is dequeued only once its plan has committed, that is, when its
chunk commits, so a rolled-back chunk leaves all its Families queued. A
Family whose planning raises an unexpected error (a lock timeout or lost
connection, say) stays queued at the back, so it is retried within seconds
without blocking the others. A Family refused by admission or by an invariant
check is not retried until its inputs or the campaign-wide inputs change, or
the hourly pass comes round. Before #640 the wrapping sweep retried it every
few minutes.

Each scheduler loop plans the queued Families in one page, in stable order.
The [bulk Family send](#bulk-family-send) plans them in chunks of several
Families per work-order transaction, each Family in its own savepoint and
each chunk within the lock-hold budget. A page holds up to 100 Families
while the previous page allocated new preparation work, and 20 after one
that allocated none, so a large send creates mail quickly without an idle
or paused campaign holding the work-order lock for long. A page also ends
once 15 seconds of planning have passed, checked between Families, which
bounds this producer's share of the scheduler loop and its 90-second
heartbeat. Ending early is pacing, not a timeout: the Families not reached
stay queued for the next loop (#394). Each such page logs
`work_budget_reached` with the budget and the elapsed seconds; with debug
logging on, every page also logs how many Families it visited. A loop with
nothing queued plans nothing and takes no work-order lock.

### Sending through the Workspace SMTP relay

Every email Stewardship sends goes through Google Workspace's SMTP relay
service, `smtp-relay.gmail.com`
([#2541](https://github.com/epiphany40223/parishkit/issues/2541)). This
covers Family invitations, reminders and receipts, Family tests, report
emails, operational and security notices, setup and readiness tests, the
mailbox check that clears a halt, and the `smoke` command. There is no
second path: Stewardship never connects to `smtp.gmail.com`. The shared
ParishKit email provider keeps `smtp.gmail.com` as its default for other
tools (see the [intro spec](../../intro/spec.md)).

- **Connection.** Port 465, TLS from the first byte, certificate checked.
  One module names the host, the port and the limits below for every
  caller (`smtp_relay`).
- **Time limits.** Each applies to one wait for the relay
  ([#4049](https://github.com/epiphany40223/parishkit/issues/4049)):

  | Waiting for | Limit |
  |---|---|
  | each step before `DATA`: the connection to one address, TLS, the greeting, and the answers to `EHLO`, `AUTH`, `MAIL` and `RCPT` | 10 seconds |
  | each step of `DATA`: the go-ahead, writing the message, and the last answer, "accepted" | 20 seconds, or what is then left of the 22 seconds after the message's work began, but at least 10 |
  | the answer to `QUIT` once the email's result is known | 2 seconds |

  Before `DATA` nothing was sent, so giving up early is safe, and a kept
  connection that died is noticed in time to use a fresh one. After it, giving
  up makes an email the relay took "Not sure it arrived". RFC 5321's ten
  minutes don't fit: a mail helper is ended after 30 seconds, and after 25 at
  the least in a [send batch](#bulk-family-send). The 22 seconds let it
  normally end by itself first and report which addresses were refused.
  `QUIT` decides nothing, and a helper for one message reports only after it,
  so a silent one must not hold back a known "accepted". A
  relay that sends its answer in drips can outlast these limits, and looking
  up a name has no limit of its own; the helper's own limit then ends it, and
  the next rule says what becomes of the email. The `smoke` command has no
  helper, so its operator ends it.
- **A helper that ends without a result**
  ([#4267](https://github.com/epiphany40223/parishkit/issues/4267)).
  This holds for every kind of email. Right before `DATA`, for each email and on
  a kept connection too, the helper reports that it is about to send it. If the
  report can't be written, it doesn't send the email. When the helper is ended at
  its limit, or ends by itself, its caller first makes sure that it is gone, then
  reads all that it wrote:
  - Without a report the email was certainly not sent, for example when looking
    up Google's address hung. That is a shared outage: the email stays due, as
    after any other. A test email made at once, by the setup or a campaign's
    pages, is not sent again; it says that it was not sent. Its helper is ended
    three seconds before the email's deadline of 30 seconds, since nothing
    but "unknown" can be recorded after it.
  - With a report, or with anything that is not exactly what a helper writes, the
    email may have been sent. It is "Not sure it arrived" and is never sent again
    by itself. So is the email of a helper that couldn't be ended.
- **Greeting.** `EHLO` carries the deployment's public host name, the
  host of `public_origin` lowercased and without a trailing dot, as Google
  recommends, never `localhost`. An origin whose host is not a DNS name of
  two or more labels greets as `stewardship.parishkit.invalid` instead:
  a loopback name such as `localhost` (the local, development and test
  profiles), an IP address, or a single-label name. The parent process
  records the name and passes it to each environment-free mail helper in
  its request.
- **Sign-in.** `AUTH XOAUTH2` as the delegated mailbox, with a token the
  service account obtains through domain-wide delegation, exactly as
  before the relay; no password is stored.
- **What Google's token address answers**
  ([#4105](https://github.com/epiphany40223/parishkit/issues/4105)). Without
  a token no email is handed over, so it is certainly not sent. Two kinds of
  answer are told apart, for every kind of email in the queue:
  - A fault of the key or its permissions halts sending, since a person must
    act. Only an answer that names one counts: `invalid_grant` (but see a wrong
    clock, below), `invalid_client`, `unauthorized_client`, `access_denied`,
    `invalid_scope`, `disabled_client`, `deleted_client`,
    `admin_policy_enforced` or `org_internal`, which are all the codes
    [Google documents](https://developers.google.com/identity/protocols/oauth2/service-account)
    for service accounts (`google.auth.refused_credential`). A key file that
    can't be read halts too.
  - Anything else is a shared outage: no answer, a secure connection that
    fails (next rule), a 429 or 5xx whatever it says, another or no code, a
    403 or 404 without one of those codes, a redirect, a web page or an empty body, a 200 without a usable token. The
    email stays due and is tried again after the pauses of
    [any outage](../../../guides/stewardship-family-mail-dispatch.md). The third
    in a row, usually within a few minutes while email is due, raises the alert
    "Email sending failed", and System health says that the mail sender paused
    after an outage and when it tries again. An email kept waiting fails after
    seven days.

  The mailbox check, the check of a new key and the `smoke` command use the same
  rule: Refused for the first kind, Unavailable for the second.
- **A secure connection that fails**
  ([#4267](https://github.com/epiphany40223/parishkit/issues/4267)).
  Any TLS fault, of the token address or the relay, is a shared outage, a
  certificate that can't be verified too. It never halts sending. The cause is a
  router, a firewall that inspects traffic or a sign-in page of the network that
  answers in Google's place, a server clock that is far off, or an outdated list
  of certificate authorities. A person may have to correct it, and the alert at
  the third outage in a row calls one. But clearing a halt cures none of them,
  and sending can go on by itself once the cause is gone. Before `DATA` nothing
  was sent, so the email stays due; a connection that breaks during `DATA` leaves
  it "Not sure it arrived". Each email that could not be handed over so logs one
  WARNING, `google_tls_failed`; a test email of the setup or a campaign's pages
  only reports its outcome. The
  [outside monitor](../operations/spec.md#status-for-an-outside-monitor) stays
  `ok` for the first hour, as in any outage, and then says "not ok" while
  Families' emails are due. The alert and Mail on System health tell of the fault
  before that.
- **A wrong server clock** ([#4066](https://github.com/epiphany40223/parishkit/issues/4066)).
  Each token request is signed with the server's own time, and Google refuses
  one whose times are too far off with `invalid_grant`, the code it also gives
  for a deleted key or a withdrawn delegation. Only when the answer's
  description names both `iat` and `exp` is it a shared outage instead of a
  systemic failure (`google.auth.refused_request_times`, for every kind of
  email in the queue). Sending then pauses and goes on by itself once the clock
  is right, three in a row raise the same alert as any outage, and an email kept
  waiting fails after seven days as in any outage. If the clock was ahead, the
  emails tried meanwhile and the end of the alert wait until the corrected clock
  reaches the times recorded then. Any other `invalid_grant` halts sending. A
  clock so far off that Google's certificate isn't valid yet, or no longer is,
  fails the TLS check first, which is an outage too. The mailbox check, the check
  of a new key and the off-site copy to Google Drive use the same rule and
  answer Unavailable, not Refused. Each refused email or Drive request logs one
  WARNING, `google_refused_for_clock`; the two checks and a test email of the
  setup, which is not sent again, only report their outcome.
- **Headers** ([#4093](https://github.com/epiphany40223/parishkit/issues/4093)).
  Every email has a `Date`, the time of that try; a retry keeps its
  `Message-ID`. Every email to a Family, Ministry leader emails, report emails
  and their samples also carry `Auto-Submitted: auto-generated`
  ([RFC 3834](https://www.rfc-editor.org/rfc/rfc3834)) and
  `X-Auto-Response-Suppress: OOF, AutoReply` (Exchange and Outlook), which ask
  mail programs for no out-of-office reply (`automatic_mail.py`). Not every
  program obeys. They hold back no bounce and change nothing for a person who
  reads or answers the email. Alerts, security notices and the `smoke` email
  don't carry them: their address may open a ticket or page somebody, and such
  a program can drop an email that calls itself automatic. No email has
  `List-Unsubscribe`, which would suggest a mailing list.
- **Admin console setup.** The relay must be turned on for the parish's
  domain before any email can go out. The
  [Google setup guide](../../../guides/stewardship-google-setup.md#turn-on-the-smtp-relay-service)
  gives the steps: allowed senders "Only registered Apps users in my
  domains", both "Only accept mail from the specified IP addresses" (the
  server's fixed public IP address) and "Require SMTP Authentication", and
  "Require TLS encryption". Google says a change can take up to 24 hours
  to apply. Comprehensive mail storage must also be on, or relayed mail is
  not kept in the delegated mailbox's Sent folder, which the runbooks use
  to settle uncertain deliveries. Nothing in the product checks that
  setting, so a copy there shows that an email was sent, but a missing copy
  never shows that it wasn't: only the Google Workspace email log does.
- **Limits.** The relay lets one sending user reach 10,000 recipients per
  rolling 24 hours and takes at most 100 recipients in one SMTP
  transaction. Each message is its own transaction, and a message has at
  most 100 recipients (`smtp_relay.MAX_RECIPIENTS`, checked when the
  message is admitted), so no transaction can pass the relay's limit.
  Stewardship's own daily limit (below, under
  [Bulk Family send](#bulk-family-send)) stays well inside the relay's.
- **Refusals.** A relay refusal ("Mail relay denied" or "Invalid
  credentials for relay", with a 5xx reply) is a configuration fault, not
  a verdict on an address. At `MAIL`, `RCPT` or the end of `DATA` it is a
  systemic failure that halts sending; the email is definitely not sent,
  and no Family's address is marked refused. "Email sending denied" halts
  in the same way at `MAIL` and `RCPT`; every other refusal at `RCPT` is in
  [What a refusal of an address means](#what-a-refusal-of-an-address-means).
  The mailbox check reads a relay refusal of its sign-in as Refused. The relay accepts the sign-in from
  any address and checks its rule only once mail is offered, so a missing
  or wrong rule usually passes the mailbox check and shows only as a halt.
  System health's halt help and the clear-the-halt check therefore name
  the relay rule as a likely cause, and the probe email after a clear is
  what tests it. The Administrator sees the likely causes in plain words:
  the relay is not turned on, the server's public IP address is not
  listed, the delegated mailbox is not a registered user, or the change
  has not applied yet (up to 24 hours). Google's daily and rate limits on
  the relay keep the existing limit handling below. The relay's
  `454 4.7.0 Cannot sign in due to a temporary problem or too many sign-in
  attempts` in reply to `AUTH` counts toward the outage pause, like Gmail's
  "temporary system problem" wording (see
  [Bulk Family send](#bulk-family-send) and the
  [Family mail dispatch guide](../../../guides/stewardship-family-mail-dispatch.md)).
- **Local profile.** The mail catcher (Mailpit) and the
  `mail_catcher` transport are unchanged, and tests never reach the relay.
  A real key beside a [mail redirect](../local-environment/spec.md#safety-guarantees)
  goes through the relay like Production, so the relay must list the
  public IP address the local machine sends from.

### Send statistics

Every outcome the mail consumers record (Family mail, receipts, Family tests
and report emails, and the helper part for operational and security alerts) carries
**send statistics** in its evidence note
([#343](https://github.com/epiphany40223/parishkit/pull/343)): per-phase
timings in whole milliseconds, how the batched helper and its SMTP
connection were used, why a connection or helper ended, the transport and
the caps in effect. They are observations for tuning and post-mortems, never
evidence: no outcome, retry or report decision reads them. The one exception
is `refused_reply` and `refused_status`, the code of a refusal of the email
or its sender (`550 5.7.1` as 550 and 5007001), by which
[a row of them](#when-the-provider-keeps-refusing-the-emails) is counted.

- **Nothing personal.** The note's `stats` object holds at most 48 values,
  each key a lowercase identifier and each value a yes/no, a whole number of
  at most 12 digits, a random helper id, or one of a closed list of words for
  the keys that take words (`transport`, `limit`, `conn_replaced`,
  `conn_end`, `helper_end`, `prev_helper_end`). The Family result validator
  `stewardship_family_smtp_result_v1` enforces this and strips the object
  before checking the outcome, and `family_delivery.send_stats()` applies
  the same rule (a unit test compares the two word lists). A new numeric key
  needs no schema change; a new word does.
- **Never at the outcome's expense.** A worker records statistics only while
  the installed validator is this release's (rechecked every five minutes).
  If the database still refuses them, the settlement is retried in the same
  transaction without them (`jobs/family_mail_results.settle_with_stats`),
  with one WARNING, so a message Gmail accepted is never recorded as failed
  because of its statistics. While they aren't recorded, refused emails can't
  be counted, so the
  [automatic stop](#when-the-provider-keeps-refusing-the-emails) may not work.
  The WARNING says so with the failure category `mail_refusals_not_counted`,
  and each refusal of an email logs one more with its code as
  `mail_refusal_code`: the code alone, never the email, the Family or the
  provider's words
  ([#3791](https://github.com/epiphany40223/parishkit/issues/3791)).
- **Reading them.** The operator's read-only
  [mail send report](../../../guides/stewardship-mail-send-report.md)
  summarizes a send's throughput, phase percentiles, connection reuse and
  retire reasons, and the local environment's
  [bulk-send rehearsal](../local-environment/spec.md#operator-script) reads
  them for its report. No Admin page shows them.

### Bulk Family send

Scheduled Family mail (initial invitations and reminders) is planned,
prepared and sent in batches, so each turn on the work-order lock covers
several Families or messages rather than one step of one message
([#430](https://github.com/epiphany40223/parishkit/issues/430)). This is
the only way scheduled Family mail is sent. Releases up to 1.33.0 also had
a one-at-a-time path, chosen by a `bulk_family_send` switch that was off by
default; [#2520](https://github.com/epiphany40223/parishkit/issues/2520)
removed both. The loader accepts and ignores an old `bulk_family_send` key
and its `PARISHKIT_STEWARDSHIP_BULK_FAMILY_SEND` variable, whatever their
value, so nothing can turn the bulk path off.

Its one setting is B (`bulk_send_batch`, 1–100, default 20), described under
**Sending** below. B is set by re-rendering the deployment (see the
[Family mail dispatch guide](../../../guides/stewardship-family-mail-dispatch.md#the-bulk-family-send-and-its-batch-size)).
A rendered document carries it only when it is not 20, and it is never part
of the provisioning record. Preparation reads, renders, decrypts and seals
outside the work-order lock
([Bulk send work outside the lock](#bulk-send-work-outside-the-lock));
sending still renders and decrypts each message under it.

Each message and each Family's preparation is still one Task, with the same
rows, owners and SQL guards. A Task can also run alone on the **per-task
path**, one Task at a time, as for a hint. That path is the bulk send's own
per-item fallback, not a separate mode: whatever a batch leaves, as listed
below, is handled there one by one. Recovery (a lease expiry,
`delivery_unknown`) works the same whichever path ran the Task. For the
same reason an upgrade from a release that sent one at a time needs no
cleanup or schema change: the preparation and delivery Tasks that release
queued are the same Task types and rows, so the drains and the per-task path
pick them up as due work, and anything running at the stop is recovered by
lease expiry.

- **Batches.** A batch is one work-order transaction. It adds items until
  its item limit, or until the time held so far plus its average item so far
  would reach a lock-hold budget of 0.75 seconds. The budget keeps holds
  inside the waits other lock takers allow: a task's lease renewal waits up
  to 2 seconds, which covers two full batches (one per consumer process)
  ahead of it; an in-flight mail check waits 1 second, and Family logins
  wait too. Each item
  runs in its own savepoint and counts only once that savepoint is released;
  an item that any guard or admission check refuses, or that is held, paused,
  cancelled or superseded, rolls back untouched and is handled later on the
  per-task path.
- **Admission checks once per item.** A send item checks its message's
  binding to its Task and its admission (pause, close, mode, epoch, gates,
  restore holds, send stops, source generation and unresolved outcomes) at
  its claim, its effect, its PREPARING progress, its submission and each
  of its guarded writes, about six times
  ([#3194](https://github.com/epiphany40223/parishkit/issues/3194)). No
  other transaction can change what these checks read while the item
  runs: most of those tables are covered by the item's own row locks or
  by triggers that take or assert the work-order lock, which the item
  holds. The source generation (`stewardship_source_current`) is the
  exception: its single writer runs under the work-order lock by
  convention only, which no SQL enforces, and the SQL dispatch guard,
  which re-reads every condition on the item's guarded writes, is the
  backstop. So inside the item only the item's own writes can change what
  the checks read. Each check therefore reads once and reuses its result
  for the rest of the item, but only while the item's transaction has
  written no row to any table the checks read. The invariant: after such
  a write, counted by PostgreSQL itself (so a write by any code or trigger
  counts), the next check reads again, so a change the item makes, such as
  an occurrence that planning skips or its own message, is seen by every
  check after it. If PostgreSQL is not counting writes (`track_counts`
  off), nothing is reused. The item's claim and progress write only Task
  rows and their audit records, which the checks do not read, so the
  result stays reused across them; the Task binding itself is checked on
  every call. A test pins the list of tables the checks read. A raised
  refusal (a held or refused check) is never reused. A returned reason
  (such as the scope replaced, delivery paused, send stopped or campaign
  closed) is reused like any result until the item's next write to those
  tables, which is safe because every caller either stops on it or acts on
  it by writing the message (cancelling or holding it). The binding of a
  report, receipt or test message is never reused, the per-task path reads
  every time, and each guarded write's SQL guard still checks its own
  conditions.
- **Planning.** The scheduler's Family sweep plans several Families per
  transaction, within the page limits above.
- **Preparation.** A worker claims, prepares and completes several
  preparation Tasks per transaction.
- **Sending.** In one transaction a mail consumer commits up to B messages
  as `submitting` (the durable record made before anything reaches the
  provider; B is `bulk_send_batch`, 1–100, default 20), fewer when the hold
  budget ends the batch first or the provider is slow (**Other mail during a
  send**, below). It then sends them one after another over its
  one SMTP connection, outside any transaction, and records every outcome and
  Task completion in budget-bounded transactions before it begins the next
  batch. Each message keeps its own Task, claim, fence and lease. Each
  message's provider deadline allows a full 30-second helper budget for every
  message ahead of it, up to a cap, and a message is launched only with at
  least 25 seconds of its deadline left, so no send starts short of time.
- **Holds before launch.** Just before each send the consumer checks its
  provider circuit and, without the lock, what family mail admission checks
  under it: mode, current campaign and rehearsal epoch, revision and
  occurrence state, production cycle, close and campaign end, pause, go-live
  gate, source reconciliation, work gates, catch-up and restore holds, and
  whether an Administrator has
  [stopped the send](#stopping-a-family-send). A message not launched then,
  or past the batch's launch cutoff or short of its deadline, is recorded as
  definitely unsent. Like the per-task path's admission holds this spends
  none of its attempt budget, and the
  Task waits in the reconciling phase until it is looked at again. A message
  whose mode, epoch or revision has changed, or a Testing message held by a
  closed go-live gate, is recorded as a definitive failure instead: it was
  never sent and can no longer be. The cutoff, a deadline shortfall and a
  helper stopped at the lease margin are logged as timeouts.
- **Crashes.** A consumer that dies after the `submitting` commit leaves at
  most one batch `submitting`, sent or not. After their lease and provider
  deadline, recovery records each `delivery_unknown`, exactly as for one
  message, and none is sent again automatically. Lower B bounds how many an
  Administrator may need to settle.
- **A database that drops out.** If the connection ends while outcomes are
  being recorded, every outcome of that transaction is lost with it, also
  those written before the cut. The consumer still holds the batch's answers
  and statistics, so it
  [waits without a lock](../operations/spec.md#kept-mail-connections) and
  records them again, first and in the same order, then the rest of the
  batch. An outcome whose commit worked but wasn't confirmed is found and
  left as it is.
- **Draining.** Only a hint for scheduled Family mail (or Family mail
  preparation) starts a drain: the consumer takes the hinted Task first, then
  further batches of due rows itself for up to 30 seconds, waiting up to
  5 seconds (polling without the lock) when it finds none, so newly prepared
  mail is sent without waiting for a scheduler loop. After the drain the
  consumer runs the hinted Task on the per-task path if no batch took it.
  Any other hint, such as a receipt, report email, Family test send or
  alert, starts no drain: its one email is sent on the per-task path. A
  Ministry leader email starts its own
  [leader email drain](#leader-email-batches) instead. The process
  heartbeat is beaten between batches and between sends.
- **Other mail during a send**
  ([#4104](https://github.com/epiphany40223/parishkit/issues/4104),
  `jobs/waiting_mail.py`). All mail shares one queue, and during a long send
  most hints in it expire unread, so other mail doesn't depend on them.
  Before each batch, of Family mail or of leader emails, the consumer reads
  without a lock which other emails are due: receipts, alerts and notices to
  Administrators, report emails, test emails and Ministry leader emails. It
  sends them one at a time on the per-task path, each with its own claim,
  lease, checks and holds. No email of a batch is claimed meanwhile.
  - The oldest email of each kind goes first, then the second of each kind.
    Often there is time for only one, so the kind that went longest ago comes
    first, also from one batch to the next: many emails of one kind don't
    hold up another. One that is refused is left alone for a minute. Of the
    alerts, those that [wait for a later one](#critical-errors-and-notification)
    of their incident come after the others, so they can't keep the newest
    from its turn, nor another incident's.
  - Such an email whose process died after the claim is recovered in a turn
    once its lease has ended, by the rules of its own hint
    ([#4121](https://github.com/epiphany40223/parishkit/issues/4121)). One
    never handed over goes out in a later turn, after the usual wait and
    within its usual attempts (a template's test email is not retried). One
    that the provider may have becomes `delivery_unknown` and is never sent
    again. An email of the kind being sent still waits for its own hint.
  - They may take as long as the batches took, at most 30 seconds at a time;
    the email that uses this up is finished. So the invitations keep about
    half of each consumer's time, however many receipts are waiting, and a
    send takes at most about twice as long.
  - No email of a batch is launched later than 60 seconds after the batch
    was claimed, and a batch takes only as many as fit into that time at the
    last batch's speed. So an email that comes due waits for one batch, about
    90 seconds at most, and then for the other mail that is ahead of it.
  - A [follow-up to refused addresses](#addresses-refused-for-now) goes with
    the invitations, on its own hint, and so does the setup wizard's test,
    since no campaign is sending before the setup is done.
- **Other jobs during a preparation**
  ([#4114](https://github.com/epiphany40223/parishkit/issues/4114),
  `jobs/waiting_jobs.py`). One worker process takes the general queue, one
  job at a time, and during a long preparation most hints in it expire
  unread too. So before each batch the worker runs the other due jobs of this
  queue, by the rules of **Other mail during a send** above: one at a time on
  the per-task path, the kind that went longest ago first, for as long as the
  batches took. No Task of a batch is claimed and no lock is held meanwhile.
  - Every kind of job of this queue takes part, such as exports, alerts, the
    preparing of report and leader emails, statistics, cleanups, and the
    campaign's start and close. ParishSoft's jobs have
    [their own queue](#worker-queues-and-processes) and never run here, nor
    does a second preparation. Where one process takes both queues, they wait
    for the preparation as before.
  - A job is never cut off to end a turn: its own time limits apply, and its
    lease renewal keeps the process alive. A long one is paid back, unless it
    ended the process: the next turn comes only when the batches have run
    about as long. So a preparation takes about twice as long at most, plus
    the last job.
  - While a preparation is due, a job whose own hint is read counts too: it
    uses up the same share, and while the batches are owed time it is left
    for a later turn or its next hint. If no batch comes for 2 minutes,
    because every preparation is held, such jobs run freely until one does.
  - The oldest job of each kind goes first. One that is refused is logged and
    left alone for a minute. One that breaks off after its claim is logged
    and, once its lease has ended, recovered in a turn, with the usual waits
    and limits of its retries. So one job that ends the process each time
    can't stop the preparation: batches run until its lease and its wait are
    over. Several such jobs can delay it, since a new process starts with a
    turn. A preparation whose own worker died still waits for its own hint.
- **Mailbox key changes.** While the Workspace mailbox key is being
  replaced, or the key a batch would use does not match, a send batch leaves
  every message to the per-task path.
- **Per-message transport.** The send batches need the batched helper's one
  SMTP session, so with the per-message transport fallback the mail
  consumers do not drain. Planning and preparation stay in batches, and each
  Family message is sent on the per-task path with its own helper, as that
  fallback always did. The
  [Family mail dispatch guide](../../../guides/stewardship-family-mail-dispatch.md#falling-back-to-one-helper-per-message)
  says how the scheduler hints them.

Testing routing and the daily sending limit are unchanged; near the daily
limit the bulk path leaves messages to the per-task path, which decides
them one by one.

The initial schedule sends once to each qualifying Family. A Family becoming
active after the initial occurrence receives one catch-up initial invitation
after source promotion. The same catch-up applies when an already eligible
nonresponder transitions from non-deliverable to deliverable after the initial
occurrence because source contact changed or provider suppression was cleared.
The recovery occurrence has a distinct key containing the durable deliverability
generation, while sharing the initial invitation's semantic fulfillment slot.
It is created once per qualifying transition, and pre-dispatch checks require
the campaign to remain open, the Family to remain eligible/deliverable and
without a live response, and no initial invitation to have succeeded. A later
transition may create another recovery attempt after a terminal failure, but no
more than one initial semantic delivery can succeed.

**A reminder missed the same way** is made again too
([#4056](https://github.com/epiphany40223/parishkit/issues/4056),
`deliverability_recovery.reminder_can_return`): the Family was missing from a
refresh, or had no usable address, when the reminder went, and later can be
emailed again. The recovery occurrence is the invitation's kind, one per
transition after the skip. Since a reminder is worth less than the risk of
sending one twice, or one that must not go, more is asked of it, and any doubt
means no email:

- Only a reminder that was skipped for one of those two reasons, with no email
  of it, in any version, ever tried. A sent, refused, failed or uncertain one
  never comes back. The bulk send counts a try when it takes up a batch, before
  the mail service is asked, so an email that it then lets go unsent (a pause,
  say) doesn't come back either.
- Only the Family's latest reminder, as for any late one. It isn't made again
  once a later reminder is due within the [lead window](#preparing-ahead-of-the-due-time),
  when the two would merge into the later one, or has an occurrence for the
  Family, whatever became of it. That holds even for a later reminder that was
  stopped or removed, or that was planned for the Family and then moved to a
  later date (the Family then gets neither until the moved one is due), and for
  the work of an earlier Production cycle, since any doubt means no email. There is no other limit but the campaign's end, as it stands
  then, which is also the only one that a late reminder has.
- Not before the reminder's own time, and only if the Family's invitation was
  delivered before that time, or a restore assumed so
  ([Reminders already sent](#reminders-already-sent), #2563).
- Every other rule of a reminder holds, then and again at dispatch: none for a
  Family that answered, is in the No-reminders WorkGroup, or has an undecided
  or assumed-delivered hold since a restore; none for a stopped send. While
  mail is paused or halted it waits like any other. A change of its text or
  time replaces it, so the Family gets the new version only.
- Catch-up at activation doesn't do this; ordinary planning does, after it.

The occurrence guard (`stewardship_initial_recovery_valid_v1`) refuses an
occurrence that breaks these rules, except the WorkGroup's, which it can't
read, and with one hour in place of the lead window. A stopped send has a guard
of its own (`stewardship_family_send_stop_occurrence_v1`). After a restore the
[Restore review](../admin-portal/spec.md#restore-release) holds every reminder
that could be made again, since it may have been already.

Reminders use the same no-submission rule as the invitation. A responder never
receives a later reminder even if it proposed email opt-out or submits again.

When recovery finds multiple overdue Family-mail occurrences for one campaign
and Family, it selects at most one for delivery. If no initial invitation has
succeeded, it sends the initial invitation and marks every already-overdue
reminder `coalesced`. Otherwise, it sends only the chronologically latest
applicable reminder and coalesces older overdue reminders. Eligibility and
submission state are checked again immediately before the selected delivery.
Future reminders that were not overdue at recovery retain their normal
schedules.

One email has all deduplicated eligible head addresses in `To`; no address from
another Family shares that message. Templates include Family names, code,
secure link, generic URL, parish/campaign values, and mode banner. Render
failure for one Family records an error and does not block others.

Mail dispatch respects the sending mailbox's daily limits. It sends nothing
more once the recipients of the last 24 hours' accepted or uncertain
submissions reach a fixed 9,750, a margin under the
[relay's](#sending-through-the-workspace-smtp-relay) 10,000 recipients per
user per rolling 24 hours, which all Stewardship mail goes through; the
margin covers sends the count cannot see, such as an address retry more
than 24 hours after its message. It stops invitations, reminders and
Family test
mail 200 earlier so receipts, report emails and alerts keep a reserve; capped mail
waits as a hold, not a failed attempt. A provider refusal at Google's own
daily or rate limit defers the message without spending its attempt budget,
suppressing an address, or counting as a provider outage; a rate limit in
reply to one message's DATA holds only that message, not all sending. So does
any reply to an address or to the data that says "rate limited", whatever its
code, except a `421 4.7.x` to an address, which holds all mail. When three
different Families' emails were held so with no email accepted in between, the
limit is the sender's: all Family mail then waits 15 minutes, with the same
CRITICAL log line and "Held at Gmail's sending limit" as at any rate limit,
and goes on by itself. While the limit lasts, one more Family, not held
before, is enough to wait again. One Family counts once, so its emails alone
hold nobody else. A reply to the data that says that the recipient is getting
too much mail (`4.2.1` or `5.2.1`) holds only that message and never counts.
`550 5.7.28`, an unusual rate of unsolicited email that "has been blocked", is
a refusal, not a limit. A message at a limit
fails visibly after 48 hours of continuous limit refusals once no mail has
been accepted in the last 24 hours, and after 7 days in any case; see
[Family mail dispatch](../../../guides/stewardship-family-mail-dispatch.md).
A limit or outage deferral is marked as a hold in the same transaction that
records the provider's outcome, so a worker crash right after it cannot turn
the deferral into a failed attempt.

Before provider submission the exact non-secret message content and intended/
routed recipients are persisted. Credential-bearing substitutions are sealed
to the dedicated token-key public key and are decryptable only by the
`mail-dispatch` worker immediately before provider submission. Admin detail,
exports, logs, and error context expose only redacted placeholders and
fingerprints. Terminal
transition to `delivered`, `permanent_failure`, or `cancelled` destroys the
sealed token/code substitutions while retaining the redacted rendered record.
In Testing, envelope recipients become the single test address, the subject/
body prominently say TEST, and intended names/addresses are safely listed.
Family credential substitutions are sealed from the Family's real code and
the campaign's active link generation, as Production mail's are
([real credentials in Testing](../architecture/spec.md#real-family-credentials-in-testing)).
Persist the rehearsal epoch, link generation and credential epoch with the
outbox and recheck them at claim and immediately before provider submission.
Old-epoch work is cancelled and scrubbed, not rebound to a new epoch. Test
delivery never marks a live occurrence delivered.

For each later Production Family message, dispatch decrypts the Family's primary reusable
token ciphertext into memory, constructs the secure link, and seals that
message's substitution. Scrubbing a terminal outbox substitution does not
destroy the primary ciphertext; its destruction at campaign close follows the
[credential lifecycle](../architecture/spec.md#family-credential-security).

Each semantic delivery has a stable application idempotency key. The dispatch
adapter supplies it as the provider idempotency key when the provider offers a
contractual idempotent-send facility, and every safe retry reuses it. Gmail
SMTP offers none: the key appears only in the `Message-ID` header, for
correlation. Provider acceptance marks success. A failure known to have occurred before acceptance is
transient and retries with shared backoff.

A timeout, connection loss, or malformed response after submission begins (for
an email, after
[the helper's report before `DATA`](#sending-through-the-workspace-smtp-relay)) is
ambiguous because the provider may already have accepted the message. The
worker first queries provider status by the stable key or returned message ID
when that capability exists. Confirmed acceptance succeeds; confirmed
non-acceptance follows normal retry/failure handling. An unresolved result may
be retried automatically only when the provider contract guarantees that reuse
of the same key cannot create a second delivery. Gmail SMTP has neither
capability, so today every such result takes the next path: the outbox row and
occurrence enter `delivery_unknown`, automatic retry stops, a deduplicated
WARNING is recorded, and Admins are notified in the portal.

The Admin delivery-resolution screen may save an evidence note, mark the
occurrence delivered when external evidence supports that result, or
explicitly authorize a resend after acknowledging that a duplicate is possible.
It offers no provider re-query, since Gmail SMTP has none. The same screen
retries a permanent failure, or an attempt the provider definitely did not
accept, without that acknowledgement.
The latter creates a numbered attempt under the same semantic occurrence; it
does not silently turn the unknown attempt into a failure. When the provider's
own record shows the attempt was not sent, the Admin may instead record that
with evidence and no resend: the attempt becomes the same definitive
non-acceptance a permanent provider failure records (the occurrence `failed`,
unfulfilled), without suppressing any recipient, and it needs no resend
admission (see the
[unsent resolution guide](../../../guides/stewardship-unsent-resolution.md));
for an Administrator report, the
[report email completion rule](#administrator-report-emails) decides whether that failure
settles its cohort. Every resolution, evidence note, and resend authorization
is audited. Until resolution, the row is not treated as successful for
delivery statistics or as eligible for an automatic catch-up duplicate.

A permanent refusal that
[speaks of the address](#what-a-refusal-of-an-address-means) records that
recipient/family, suppresses that normalized address until its source value changes or an Admin clears the
refusal after verification, and continues. A Family whose every otherwise
eligible address is suppressed is included in the
[Campaign Family directory's mailing columns](../reports/spec.md#mailing-columns).
A systemic provider, configuration or credential failure stops new sending in
every mail consumer of the `mail-dispatch` container until it restarts or an
Administrator [clears the halt](../admin-portal/spec.md#clear-a-halted-mail-sender),
and three consecutive shared outages pause a consumer (ten minutes for Family
mail, five for Administrator alert and security mail) and then
admit one probe; both raise the CRITICAL `mail_provider_failed` incident
([a follow-up's fault](#addresses-refused-for-now) too)
rather than a flood of identical failures (see the
[Family mail dispatch guide](../../../guides/stewardship-family-mail-dispatch.md#two-mail-consumers)).

### Bulk send work outside the lock

In the [bulk Family send](#bulk-family-send), preparation does each Family's
reading, rendering, decryption and sealing outside the global work-order
lock, and prepares scheduled Production reminders before they fall due. Only
a short recheck and the writes stay under the lock
([#447](https://github.com/epiphany40223/parishkit/issues/447)). Sending has
no builds: each message is rendered and decrypted under the lock, in the
batch transaction that commits it `submitting`. The measurements are in the
[BG-12 work package](../../../plans/stewardship/background-processing.md#bg-12-faster-bulk-family-send).

Two constraints hold:

- **Every Production credential stays valid.** Preparation and sending only
  read each Family's code and link token: no rotation, regeneration,
  re-encryption or change to how they are looked up, so mail already sent
  keeps working.
- **Nothing is sent before its due time.** One condition of the occurrence
  guard lets preparation run before the due time (below); every other guard
  is the same for a build as for work done under the lock.

It is part of the bulk send and has no switch of its own. Before
[#2520](https://github.com/epiphany40223/parishkit/issues/2520) the bulk
switch turned it on and off with the rest of the bulk send.

#### Building outside the lock

- **No threads or extra connections.** The worker builds serially, between
  its batches, on its own database connection. The runtime budgets three
  connections per process, and a fourth would need role, grant and upgrade
  check changes. Building therefore frees the lock for other processes (the
  mail consumers, sign-ins); it does not make one process
  faster on its own.
- **One snapshot per build.** A build reads everything it renders from (the
  occurrence, the Family's source inputs, the content version,
  the applied integration, hosted files and branding assets) and its
  fingerprint in one `REPEATABLE READ` transaction, rendering inside it or
  from what it prefetched there. It then decrypts or seals in a short second
  transaction that holds only the credential key-set lock (shared,
  non-waiting, with its inventory check). That second transaction reads
  outside the snapshot; the token generation, credential epoch and key
  inventories only move forward and are rechecked under the work-order
  lock, and a build whose second read differs from its snapshot is dropped.
- **Dropped builds.** A busy key-set lock (a rotation in progress), an
  inventory or ParishSoft data that is not current, a ticket no longer
  pending in the current mode, a serialization failure (`40001`) or any
  other error drops the build, and the item is prepared inside the lock.
- **A small lookahead, carried forward.** A batch's lock hold fits only a
  few items, so the worker builds until it holds as many builds as its last
  batch committed items, plus two, and the batch tries only items it has
  tried to build (always at least the first). Builds a
  batch does not reach carry over to the next batch and are rechecked there;
  they are dropped when their item is no longer waiting and at the end of
  the drain. A build holds the redacted message and the sealed
  substitutions, never a plaintext code or link.
- **Recheck under the lock.** Each item compares its fingerprint in one
  query inside the batch's lock transaction. If it matches, the prebuilt
  result is written through the same code and guards as any other. If not,
  the item is rebuilt inside the lock, so a change costs time, not
  correctness. A guard refusal still leaves the item to the per-task path.

#### Preparing ahead of the due time

Preparation is serial in the one worker, so a Production reminder's
preparation runs in a lead window of two hours before its due time, leaving
only sending at the due time. The initial invitation at a campaign's start
cannot be prepared ahead, because no occurrence may be created before the
campaign's configuration starts.

- **Planning ahead.** The scheduler plans a Production
  reminder's Families once its due time is within the lead window, instead
  of at the due time. Catch-up invitations are not planned ahead.
- **Planning horizons.** Preparation re-runs `plan_family` under its claim,
  looking up to the current time plus the lead window for a Production
  reminder whose occurrence is due within that window, and otherwise up to
  the current time. The horizon depends only on the
  occurrence, so a preparation Task runs the same on a batch or on the
  per-task path. The planning
  a send runs at dispatch (`plan_family` in the commit half of
  `begin_submission`) looks only up to the current time.
- **Catch-up merging.** Because preparation plans up to two hours ahead, an
  older reminder that is due but unsent can be merged into the newer one up
  to two hours before the newer one is due; the Family is then mailed once,
  at the newer reminder's due time. Two reminders less than two hours apart
  merge this way. Only a reminder-only group looks ahead: a Family whose initial
  invitation is still owed plans at the current time, so an unsent
  invitation never absorbs a reminder early.
- **The occurrence guard.** In `stewardship_occurrence_guard_v1`, the branch
  that admits a running claim under a fenced task (a move to `running`, or
  an update that stays `running`) refuses it while the occurrence is not yet
  due (`NEW.due_at > instant`), except that for a `family_mail_prepare` task
  on a Production occurrence it refuses only when it is due more than the
  lead window (two hours) later. Preparation's own guard
  (`stewardship_family_mail_write_admitted_v1`) needs that running claim.
- **Nothing is sent early.** The dispatch guard
  (`stewardship_family_dispatch_live_v1`) refuses a message
  whose occurrence is not yet due, and so does the occurrence guard for
  a delivery task's claim. The message's delivery Task is
  enqueued with `not_before` at the due time, so mail consumers do not claim
  it early and hold it in a retry loop.
- **Changes between preparation and the send are caught.** The dispatch
  guard, with `disposition`, rechecks every message when it is committed
  `submitting`: no live response (a Family that responds during the lead
  window is not sent the reminder), eligibility and deliverability, the
  current revision, pause, close, mode, gates and the current token
  generation and credential epoch. Dispatch renders each message again
  from current inputs, so content edited during the lead window is sent as
  edited.
- **Refresh holds.** The
  [bulk-send hold](#daytime-refreshes-wait-for-a-bulk-family-send) counts
  preparation tasks, but only messages whose occurrence is
  already due, so a prepared reminder does not hold daytime refreshes for
  the rest of its lead window. They are therefore held while preparation
  runs and resume once it ends, until the send itself begins. If a refresh
  does promote during preparation
  (past the source-age allowance), the promotion marks the population dirty
  and preparation's guard refuses writes until the population is rebuilt, so
  preparation pauses for that rebuild; the lead window absorbs it.
- **The lead window follows the nightly refresh.** The nightly full refresh
  (02:00 by default) runs before a 08:00 reminder's lead window (from
  06:00); a deployment whose nightly time falls inside a lead window is
  flagged by a WARNING `refresh_lead_window_conflict` line (#584, category
  `full_refresh_in_lead_window`) when the scheduler first plans the
  campaign under its configuration (once per process for each campaign and
  configuration). It is process-log advice, not an operational incident.
  The other configured full refresh times, and hourly or quarter-hour full
  refreshes, are checked the same way. With the
  [refresh schedule](#refresh-schedule)'s automatic exclusions on, only the
  nightly refresh can still fall inside a window, and the settings page
  shows it too.
- **Pages and health ignore what is not yet due.** The send progress panel's
  latest send and its upcoming list, and the due-work health check
  (`SCHEDULER_LAG`), count only occurrences and Tasks that are due, so a
  prepared reminder appears as upcoming, not as a send in progress or late
  work.
- **Testing** plans at the due time.

#### Bulk preparation builds

For each Production item the build reads the ticket's occurrence, the
Family's source inputs and the template, renders the message and seals its
substitutions. Its fingerprint covers the occurrence version, the Family's
source generation, eligibility, deliverability, response and code
ciphertext, its unresolved address refusals, the promoted source and the
population built from it, both configuration rows the render reads
(the system's active configuration and the campaign's active configuration
values, such as its name and banner), the template, the Production cycle,
all hosted files' public links and all ready branding bundles (a
superset of the files and assets the template names), the active token
generation, credential epoch and the Family's link token row, and the key
inventory digests. Inside the batch's lock
transaction each item still claims its ticket and runs `disposition` and
`plan_family` before the fingerprint is compared.

Testing items prepare outside the lock as Production items do: they read and
seal the Family's real credentials and write none
([#205](../architecture/spec.md#testing-use-of-real-credentials)).

#### Bulk send builds

> **Status:** not built (deferred to
> [#554](https://github.com/epiphany40223/parishkit/issues/554)). The
> Administrator closed
> [#447](https://github.com/epiphany40223/parishkit/issues/447) on
> 2026-12-09 because the bulk send is fast enough for the next campaign, and
> the parked drafts for these builds were closed as not needed. Sending still
> renders each message and commits it under the work-order lock, as before.
> The rest of this section is the design that was not built.

For each candidate message the build would re-render it from current inputs,
decrypt its sealed substitutions and build the provider message. Its
fingerprint would cover the message's and its occurrence's versions, both
configuration rows, the hosted files and branding assets the template names,
the source generation, and the version and digest of the link token, in
both modes, so an in-place token change is caught. Recipient refusals and
their resolutions would not be fingerprinted: the existing recipient check
(`stewardship_family_mail_recipients_v1`) would refuse a stale recipient list
at the commit. Inside the batch's lock transaction each message would be
committed `submitting` as today (`bound_dispatch`, `disposition`, the commit
half of `begin_submission` with `plan_family`, and the dispatch guards) after
its fingerprint is compared. Testing sends would use this path too, since
sending writes no credential.

#### Batches, crashes and stale state

- **Batched intent and outcomes, as today.** Each send batch commits its
  "about to send" (`submitting`) records before any of its messages reaches
  the provider, then sends them over the consumer's connection, then
  records their outcomes in budget-bounded transactions. A crash leaves at
  most one batch per mail consumer (two by default, `mail_consumers`) whose
  outcomes are unrecorded. Recovery records those messages
  `delivery_unknown` for Administrator review, and none is ever sent again
  automatically.
- **Stale state is accepted.** A Family that submits after its message's
  `submitting` commit but before the send still gets that message, for
  example a reminder moments after submitting. The Administrator accepts
  this; the window is one batch's sending time.
- **Transitions and contention.** Pause, close, mode changes and every other
  transition still commit under the exclusive lock, so the next batch's
  commit sees them, exactly as the bulk send does today. Family sign-ins
  still contend with the batches about as they do today: planning takes the
  runtime row `FOR UPDATE` while sign-ins take it `FOR SHARE`, and each
  batch's hold stays within its 0.75-second budget, except that an item
  rebuilt under the lock costs about as much as one item today (about 0.8
  seconds on the validation host). Pages, reports, send statistics and
  recovery are unchanged, because the rows are the same.

A streamed design that prepared in sets under a new run owner was specified
and then deferred, since it needs a larger guard migration
([#554](https://github.com/epiphany40223/parishkit/issues/554)). It is
revisited only if a measured send on this path still takes more than about
15 minutes.

### Stopping a Family send

An Administrator may stop one Family send
([#531](https://github.com/epiphany40223/parishkit/issues/531)), in Testing
and in Production. A send is what the Mail queue's
[Family send progress](../admin-portal/spec.md#family-send-progress) panel
calls one: one revision of one invitation or reminder schedule of the
current campaign, in the current mode and, in Production, the current
Production cycle. The panel's
[Stop this send](../admin-portal/spec.md#stop-this-send) records a stop,
from the browser or the command line. Whoever may pause live delivery
may stop a send, and nobody else: the same Administrator capability, and in
SQL the same live-session and authority check as the pause control.

**The stop record.** A stop is one immutable `FamilySendStop` row (see
[Schedule revisions and fulfillment](../data/spec.md#schedule-revisions-and-fulfillment)),
unique per send: schedule definition, revision, mode, Production cycle
(0 in Testing) and, in Testing, the rehearsal it was made in (see below).
Its guard (`stewardship_family_send_stop_guard_v1`) admits it
only from the web login, or the schema owner, while that transaction holds
the campaign and work-order locks. It also requires:

- a live Administrator session of the named actor, as the pause control
  checks one;
- the current campaign's current revision of an invitation or reminder
  schedule, in the current mode and Production cycle, with the revision
  already due or planned ahead;
- in Testing, the campaign's current rehearsal, which the stop names (a
  Production stop names none);
- a campaign that sends in that mode: a draft in Testing, or scheduled,
  active or closed in Production;
- no restore review, no closed go-live gate and no unreleased work gate;
- a preview at most five minutes old; and
- the counts it names equal to what the stop applies at that moment.

A second stop of the same send is refused. The row stays as history; it is
never changed or removed while its campaign exists.

While the campaign's [activation catch-up](#activation-catch-up) is
unfinished, the web service refuses a Production stop, under those same
locks, because the catch-up's checkpoint guard requires an occurrence of
every due invitation and reminder for each Family, so the catch-up could then
never finish
([#3722](https://github.com/epiphany40223/parishkit/issues/3722)).

**A Testing stop belongs to its rehearsal.** A Testing stop is in force only
while the rehearsal it was made in is the campaign's current one, as a
Testing preparation is (`RehearsalEpoch`; see
[Family campaign identity](../data/spec.md#family-campaign-identity)). A
go-live clears the campaign's rehearsal, and its cleanup deletes that
rehearsal's Testing occurrences but never a stop. So after a go-live is cancelled or
withdrawn, the new rehearsal owes the send again, as it would have without
the stop, and can be stopped on its own. A Production stop names no
rehearsal and is always in force.

**What the stop settles at once.** In the same transaction, the stop's
effect (`stewardship_family_send_stop_effect_v1`) settles every part of the
send that no worker is using, exactly the rows its counts name. These are
the send's `pending` and `running` occurrences that the schedule work view
does not mark as blocking, the same test a schedule edit applies (see
[Schedule replacement and removal](#schedule-replacement-and-removal)).
Each such occurrence becomes `skipped` with the reason `send_stopped`. Its
prepared email, when it is `pending` or `retry_wait`, is cancelled unsent
with the same reason, and its sealed code-and-link reference is scrubbed,
as for any cancellation. Its waiting preparation and delivery tasks are
cancelled. Family codes and links are never touched: the stop acts only on
unsent mail.

**What the stop leaves to its owner.** Work in flight is settled by its own
owner, never cancelled under it:

- An email being handed to the mail service (`submitting`) keeps the outcome
  the provider gives it: accepted, refused, or not sure it arrived, recorded
  normally. A refusal for now is not tried again: the email is cancelled as
  `send_stopped` when it is next looked at.
- An email not sure it arrived (`delivery_unknown`) stays for an
  Administrator to resolve, as always. Accepting it, or recording that it
  was not sent, works as before. Sent mail offers no resend of it, says
  why, and refuses one on the page and the command line, as for every
  email of a stopped send
  ([resolution questions](../admin-portal/spec.md#resolution-questions); a
  default, pending the Administrator's decision). A resend authorized
  before the stop is cancelled unsent as `send_stopped` before it goes out,
  since it belongs to the stopped send.
- An email a bulk batch committed `submitting` but has not launched yet is
  not sent. The bulk send's check just before each launch (see
  [Bulk Family send](#bulk-family-send)) reads the stop, records the email
  as definitely unsent (a hold, which spends no attempt), and the
  per-task path then cancels it as `send_stopped`. So a stop takes
  effect no later than the next email, even within a batch. The one email
  already being sent at that moment finishes, and its outcome is recorded.
- A [follow-up to an address refused for now](#addresses-refused-for-now) of
  an email already delivered ends as `send_stopped` when its next try is due.
  The preview counts it apart, and a send with only follow-ups left can be
  stopped ([Stop this send](../admin-portal/spec.md#stop-this-send)).
- A preparation or delivery claim that is under way finds the stop when it
  next plans or is admitted: planning skips its occurrence as
  `send_stopped`, and Family dispatch admission cancels its email.

A consumer that dies after a batch's `submitting` commit leaves its emails
to recovery, stop or not: after their lease and provider deadline they
become `delivery_unknown`, since nobody can tell whether each was launched,
and none is sent again automatically. Abandoned preparation recovers
through its normal path and finds the stop when it plans.

**Nothing new is planned.** Once a send is stopped, Family planning creates
no occurrence for it and skips its unused pending occurrences as
`send_stopped`. This covers the scheduler's sweep, preparation, dispatch,
activation catch-up and an invitation or reminder made again after a
deliverability change. The paused-delivery resume plan does the same
(`stewardship_delivery_family_recovery`): it materializes nothing for a
stopped send and skips its pending occurrences as `send_stopped`. A Family
whose invitation was stopped is treated like one whose invitation was
skipped: its reminders wait behind it (`initial_unfulfilled`), so a stop
never makes a reminder a Family's first email. The Family send panel counts
those reminders as held, not remaining, so the reminder send can finish
([Family send progress](../admin-portal/spec.md#family-send-progress)).
Beneath all of these, the
database refuses a new occurrence of a stopped send, and any claim that
would move one of its occurrences to `running`
(`stewardship_family_send_stop_occurrence_v1`). No worker can therefore
prepare or submit an email of a stopped send, whatever it planned.

**The Families a stop skipped get nothing from that send.** A stop never
sends again by itself. Only a change that moves the stopped schedule
afterwards emails them: [Send to the rest](#sending-a-stopped-send-to-the-rest),
the way the Mail queue offers. Dates and mail schedules shows a stopped
schedule that prepared any email as sent and read-only, so the only other
change that moves it is a schedule change recorded through the schedule
change's own confirmation. A send stopped before any of its emails was prepared has no work
there, so that page shows it "Not sent yet" and it can still be edited like
any schedule whose time has passed; saving an edit that changes its date or
time is a third such change, at the time the edit gives (while it waits to
be applied, the Mail queue's offer line says another change waits). Each
makes a new revision, which is a new send and is not stopped, and it is
owed to every Family whose slot is not fulfilled, exactly as after any
edit (for a send stopped before any email, every Family it would email).
Families the stopped revision reached keep their fulfillment and are not
emailed again. A change that keeps the schedule's kind, date and time and
changes only its email, such as a change to the email's text on Pages and
emails, keeps the send stopped instead
([Keeping a stop across an email change](#keeping-a-stop-across-an-email-change)).

### Keeping a stop across an email change

A stopped send stays stopped when its email is edited
([#2553](https://github.com/epiphany40223/parishkit/issues/2553)). A change
to an email's text on Pages and emails switches every schedule that sends
that email to a new revision with the new text and subject, and keeps each
schedule's kind, date and time. Without more, the new revision of a stopped
schedule would be a new, unstopped send whose time had already passed: due
at once to every Family the stop skipped, with no preview, no confirmed count
and no invitation-before-reminder check, which is what the stop was for.

**The carry.** So when the configuration installer applies a change, each
stop in force of a replaced revision is carried to the new revision in the
same transaction, when the two revisions differ only in their email: the
same kind, campaign and due time, and the same saved values but for
`template_version` and `subject` (the same date and time among them). A
stop is carried per mode, Production cycle and rehearsal: a Testing stop
made in the current rehearsal, and a Production stop of the current
Production cycle, each into its own carried stop; a Testing stop of an
ended rehearsal is not in force and is not carried. Planning, the
paused-delivery resume plan and the database's occurrence check then see
the new revision stopped, exactly as the old one was, so nothing of the
send goes out. A Family whose invitation was stopped keeps its reminders
held. A carried stop can be carried again by a later change to the email.
The rule is the revisions', not the page's: an edit on Dates and mail
schedules that changes only which email a stopped schedule sends keeps
it stopped too.

**What is not carried.** A change of date or time makes a new send, as
[Stopping a Family send](#stopping-a-family-send) describes: Send to the
rest's own change, a schedule change recorded through its own
confirmation, and an edit on Dates and mail schedules that moves the
schedule. These are the deliberate ways to send it again. A removed
schedule has no new revision to carry a stop to.

**Where it is done.** The schedule activation
(`stewardship_schedules_activate_v1`) runs with its caller's rights, so the
carry is a definer trigger on the selection record its definer selection
effect writes in the same statement
(`stewardship_family_send_stop_carry_v1`, frozen file 0216). The stop guard
(`stewardship_family_send_stop_guard_v1`) admits a stop naming `carried_from`
only from inside that activation: from within a trigger, for the revision
the definition update's own selection record, written in that very
statement, put in place of the carried stop's revision, under the applied
configuration and the activation's correlation, as an exact copy of a stop
in force of a revision that differs only in its email. The selection record
must carry the definition's version, actor and correlation, as the schedule
reconciliation checks. A stop inserted directly, from the web, the owner or
any other login, is refused. The configuration installer, bootstrap and
Admin recovery logins may insert selection records themselves, but a
selection version is unique per definition and the definition update
already holds its own, so a record they insert carries nothing: its stop is
refused. Every other stop is checked exactly as before. The carried
stop's effect finds no work of the new revision, so it settles nothing.
The replaced revision's leftovers are settled as `schedule_replaced`, as
for any replacement.

**Recorded.** The carried stop keeps the stop it carries: who stopped the
send and when, and the evidence of that stop. Its correlation is the
activation's, which `schedule_selected` (with the old and new revisions)
and the change's other events share, so it names the change that carried
it. Its `impact` names the stop it was carried from and the revision first
stopped; see
[Schedule revisions and fulfillment](../data/spec.md#schedule-revisions-and-fulfillment).
No event of its own is recorded.

**Then.** The Mail queue's Family send panel keeps showing the stopped
send, with what it sent, its Stopped line and count
([Family send progress](../admin-portal/spec.md#family-send-progress)): a
stop carried from the latest send is that send's stop. The offer line, Send
to the rest and its See the email sample work on the new revision
unchanged, so they show the corrected text, and the preview counts who got
the stopped send from the revision first stopped. The Pages and emails
review lists a stopped schedule under **Stays stopped** before the change is
applied
([Default content](../admin-portal/spec.md#default-content)).

**Send to the rest and reminders already sent.** A carried stop's revision
keeps the stopped revision's due time and is never set ahead (its time had
passed when it was made), so the carry changes neither Send to the rest's
new time (for an invitation, one minute before that due time) nor which
Families a stopped reminder is still owed to: for
[Reminders already sent](#reminders-already-sent) a carried stop is one
more stop of an earlier revision, at the same due time. A stopped reminder
re-dated to a later time is a new send at that time, which nothing
carries a stop to; a later change to its email, which keeps that time,
finds no stop to carry, so the reminder is still owed by the normal rules
to the Families whose invitation came before its new time.

### Sending a stopped send to the rest

The Mail queue's
[Send to the rest](../admin-portal/spec.md#send-to-the-rest) sends a
stopped Family send to the Families it
skipped ([#2546](https://github.com/epiphany40223/parishkit/issues/2546)).
It does not reopen the stopped revision: a stop is permanent, and the
database refuses new work of a stopped send. Instead it makes a new
revision of the same schedule, due at once (**The new time**, below),
through the ordinary
[schedule replacement](#schedule-replacement-and-removal). So the same
locks, audit, counts and guards apply as to any schedule edit. The
Administrator capability that may stop a send may do this, and nobody else.

**Which send.** A stopped send of the current campaign that has not been
sent to the rest, whatever send the Family send panel shows
(`jobs/send_rest_offer.py`, read in the panel's own lock-free snapshot):
its stop is in force (in Testing, in the current rehearsal), its
schedule's current revision is still the stopped one (or one a change to
its email carried the stop to,
[Keeping a stop across an email change](#keeping-a-stop-across-an-email-change)),
and the campaign
still sends that email (a draft in Testing; scheduled or active in
Production). There is at most one per schedule. When there are several,
the offer names the first of these that applies, so a send that can't be
acted on never hides one that can:

1. one that can be sent to the rest now (the offer line's ready state);
2. else one waiting for something else to finish or be resolved first:
   its own Send to the rest being applied, another change waiting, its
   time not come yet, emails still going out or not sure they arrived;
3. else an invitation in the campaign's first minute, which can't move a
   minute earlier (the offer line's rule state; see **The new time**), but
   whose Families are still left out;
4. else one with no Family left to email (always so once the campaign's
   end has passed on the campaign clock: planning then emails nobody, as
   the panel's own scope already says, even before the campaign is
   closed).

Within each, the invitation comes before a reminder (a Family's reminders
are held behind its stopped invitation, so the invitation goes first),
then the most recently stopped. Once the named send is sent to the rest
its revision is replaced, and the offer names the next. So every stopped
send with Families left is reached in turn, an invitation included after
a reminder's time has passed, except an invitation in the campaign's first
minute ([#2563](https://github.com/epiphany40223/parishkit/issues/2563);
see [Reminders already sent](#reminders-already-sent), which also says
which Families a stopped reminder is still owed to). Sent mail's
`send_stopped` reason, which names Send to the
rest, points at a line that is there while a stopped send is left; once
every stop has been sent to the rest, older reasons describe a control no
longer shown. The offer stops at the first ready send and reads each send's
counts only as far as its state needs: the panel's own counts when it is
the panel's send, and the Families owed only once no earlier state
applies. The preview makes the same choice, then read that send in full; the preview names the send, and its
signed binding names the stopped revision, which the confirmation
rechecks.

It is confirmable only while no configuration request naming that schedule
is unfinished (not yet applied, failed or cancelled): a Send to the rest of
its own (then the offer says it is being applied) or any other change, such
as a Pages and emails change to the email it sends (once applied, that
change keeps the send stopped, and Send to the rest then sends the new
text). A send can be stopped
only once it is due, since the panel follows only due sends, so the
stopped revision's own time has normally passed, and the new revision is
always due at once. Should the stopped revision's due time still be later
than now on the campaign clock, the offer and the preview say it is not
due yet, with nothing to confirm, and the confirmation refuses it, so a
reminder is never sent early.

**The new time.** The change always moves the schedule's date and time,
so it always makes a new revision (the database's schedule activation
keeps the current revision when the values are unchanged), and the new
time has always passed, so the new send is due at once. Nothing else of
the schedule changes: its email and kind stay.

- **An invitation keeps its time, one minute earlier**: one minute before
  the stopped revision's due time, written as a date and time in the
  campaign's time zone
  ([#2563](https://github.com/epiphany40223/parishkit/issues/2563)). It is
  never moved after a reminder, so every reminder stays after it, as the
  campaign's rules require, however many reminders' times have passed. The
  Families it reaches skip the reminders already sent
  ([Reminders already sent](#reminders-already-sent)). A second stop and
  Send to the rest moves it one more minute earlier, so each is a new
  revision. The minute is subtracted from the instant, not from the
  written clock time, and the result is then written in the campaign's
  zone, so the written date and time always differ from the stopped
  one's (a new revision: activation compares the saved values) and the
  new send is never later than the stopped one. Around clock changes:
  - when clocks spring forward, 3:00 AM just after the gap (where clocks
    jump from 2:00 to 3:00) becomes 1:59 AM, exactly one minute earlier;
    the civil 2:59 AM, which does not exist and would read as 3:00 AM
    again, is never written;
  - when clocks fall back, a written time in the repeated hour reads as
    its first occurrence (as every schedule time does), so an invitation
    at the end of that hour (2:00 AM where clocks fall back at 2:00)
    becomes 1:59 AM, which reads as the first 1:59 AM, 61 minutes
    earlier: still past and still before every reminder.

  An invitation in the campaign's first minute can't move a minute
  earlier, since that is outside the campaign: the offer says so (its
  rule state) and offers no button.
- **A reminder moves to now** on the campaign clock
  (`stewardship_campaign_now_v1()`), in the campaign's time zone, to the
  minute (the seconds dropped, so it is never in the future). When that is
  the schedule's saved date and time already (the send was stopped and
  sent to the rest in the minute it fell due), it is one minute earlier. A
  reminder that belongs to a remembered series leaves it, as any reminder
  moved off its rule's dates does.

**One schedule change.** The preview builds the same change document as a
schedule change (`{"schedules": [{"id", "date", "time"}]}`), through the
same forms, review and signed intent, and the confirmation records it as a
schedule change's confirmation does (`admin_editing.confirm_intent`):

- it is refused, with the review's own counts, while work of the stopped
  revision blocks a replacement (an email being handed over or not sure it
  arrived, an email waiting to be resent after a resolution, running
  preparation), as for any edit;
- the candidate must keep the campaign's rules: one invitation before
  every reminder, distinct times and every email inside the campaign. The
  new times above keep them (an invitation never passes a reminder), except
  an invitation in the campaign's first minute, which the offer checks
  before offering the button (the new date and time before the campaign's
  start), since a refused preview would be a dead end. The preview's
  review still checks them all and, should one refuse, the preview says so
  with the rule's words and nothing to confirm;
- the confirmation is
  [fresh-gated](../admin-automation/spec.md#fresh-gated-actions-from-the-command-line)
  as a schedule change's privileged path is (`confirm_intent` with
  `privileged`): from the command line it holds the automation session
  `FOR SHARE` under the work lock and records `automation_fresh_gate`,
  and a repeat of a recorded confirmation passes the same check without
  recording it again;
- the confirmation rechecks the applied configuration and the campaign's
  work fingerprint under the work lock, as a schedule change's does, and,
  in the request's own transaction, that the schedule's current revision
  is still the stopped one and due, the stop is still in force, no email
  of it is still going out or not sure it arrived, the mode and campaign
  are unchanged and no other unfinished request names the schedule. It
  then recounts the Families the new send would be owed, with the same
  rules as the preview, and refuses when none is left. Otherwise nothing
  is recorded and the preview must be requested again.

The configuration installer then applies the request like any schedule
edit: `schedule_selected` records the old and new revisions, and
`stewardship_schedule_reconcile_v1` settles what is left of the stopped
revision with `schedule_replaced`. The stop stays as history.

**The new send.** The new revision is not stopped, since a stop names its
revision and the change moves the send time, so the stop is not carried to
it. Family planning owes it to every Family whose slot is not
fulfilled, exactly as after an edit: the Families the stop skipped, those
the stopped send never reached, and those whose email of it failed and
can still be emailed. Families who got the stopped send keep their
fulfillment and are not emailed again. For an invitation, each Family it
reaches skips the reminders already sent and gets only those still to
come, after its invitation. For a reminder sent to the rest, a Family
whose invitation was delivered at or after the stopped reminder's time is
not owed it either. Both are in
[Reminders already sent](#reminders-already-sent). Nor is a Family that
[a later reminder](#an-earlier-reminder-after-a-later-one) has reached.
Everything that governs
any send still applies: the live-delivery pause, the mail halt, the
rolling daily limit, Testing routing to the Testing recipient, and the
Production cycle. Sent mail still refuses a per-Family resend of the
stopped send's emails (`send_stopped`): this action is the deliberate,
whole-send way to reach the Families it skipped, so a stop is never
undone one Family at a time by accident.

Confirming records `family_send_rest_requested` (subject: the
configuration request; `count`: the Families the new send was owed when
the confirmation recounted them under the work lock, not the preview's
count, left out while it cannot be known), in the request's own
transaction. (The retired `send rest-confirm` command also recorded
`admin_cmd_send_rest_confirm`; #2780 removed it.)

#### Reminders already sent

The Administrator decided (2026-12-03,
[#2563](https://github.com/epiphany40223/parishkit/issues/2563)): "A
family should never get a reminder before it gets an invitation. If
reminders go out before family X gets an invitation, then family X just
skips that reminder." So Send to the rest of an invitation works after a
reminder's time has passed, and each Family it reaches gets only the
reminders still to come. The campaign's rule that every reminder comes
after the invitation is about planned dates and stays unchanged in the
schedule review, the configuration validator and the database; Send to
the rest keeps it by keeping the invitation's time
([The new time](#sending-a-stopped-send-to-the-rest)).

**Each Family's own invitation decides.** For the invitation's Send to the
rest nothing new is needed in planning: it is how Family planning already
treats a Family whose invitation comes late. While the stop is in force, a
skipped Family's due
reminders wait behind its stopped invitation (`initial_unfulfilled`;
counted as Held on the
[Family send panel](../admin-portal/spec.md#family-send-progress)). Once
the new revision applies, its invitation is due at once. When Family
planning (`plan_family`: the scheduler's sweep, preparation and dispatch
alike) next plans that Family, the Family's group holds the new invitation
and every reminder whose time has passed; `plan_recovery` selects the
invitation and marks each of those reminders `coalesced` into it
(`missed_family_recovery`), with a `coalesced` fulfillment, so no later
planning sends them (see the missed-occurrence rule in
[Schedule replacement and removal](#schedule-replacement-and-removal)). A
group whose invitation is still owed never looks ahead, so reminders whose
time is still to come are not in it: each goes out at its own time once
that Family's invitation has been delivered (a reminder whose time comes
first is skipped, below). The paused-delivery resume plan
(`stewardship_delivery_family_recovery`) selects the invitation and
coalesces those reminders the same way. Whether a reminder may go to a
Family reads that Family's own invitation (its delivered fulfillment),
never the invitation schedule's date.

A reminder whose time comes after the Family's invitation was planned but
before it is sent is skipped too. The rolling daily limit puts off the
invitation's email before it is handed over, and dispatch
(`begin_submission`) plans the Family again (`plan_family` with
`dispatch`) at every attempt: the invitation's waiting email is still
safely cancellable there, so a reminder now due joins the group and is
coalesced into the invitation, and any email prepared for it is cancelled.
A pause works the same way: the resume plan coalesces it, and dispatch
plans again. "Already sent" therefore means the reminder's time had passed
when the Family's invitation was dispatched, whether or not the reminder
reached any Family, which is the Administrator's rule. The one exception
is the few seconds while the invitation's email is being handed to the
mail service (`submitting`): the group is then blocked, and a reminder
falling due in exactly that moment follows the invitation; it never comes
first.

**A stopped reminder.** When a reminder was stopped too, a Family reached
later by the invitation's Send to the rest has that reminder's occurrence
skipped as `send_stopped` (it belongs to the stopped send), not coalesced,
so nothing covers its slot, and a later Send to the rest of the reminder
would otherwise owe it to that Family. The Administrator's rule decides
it: that reminder went out (to the Families it reached) before the
Family's invitation, so the Family skips it. So a reminder schedule with
a stop on an earlier revision (in this mode and Production cycle; in
Testing, this rehearsal) whose current revision is a resend due at once
(its due time not after the moment the revision was made: a Send to the
rest, or an edit into the past) is owed only to Families whose invitation
was delivered before the reminder's own time: the due time of its latest
selected revision set ahead (due after the moment it was made), or, when
none was, the earliest such stopped revision's, and never later than the
resend's own due time. So a chain of Sends to the rest keeps the original
time, and a reminder re-dated to a later time, then stopped again or its
text edited after that time, counts from the new time. A restore review's
assumed delivery counts as before; an invitation not sure it arrived counts
from when an Administrator resolved it as delivered. A reminder re-dated
to a later time instead, still ahead when its revision was made, is a new
reminder at that time: it is owed by the normal rules, so a Family whose
invitation came before that new time gets it, the Families reached late
included, since it now comes after their invitation. Every reader of who
is owed applies this one test:

- Family planning (`plan_family`) creates no occurrence for any other
  Family, and skips an existing one (made by the resume plan or
  activation catch-up) with the reason `invitation_after_reminder`, which
  never coalesces into anything;
- the panel's and the offer's counts (`send_progress`'s owed and
  `owed_afresh` reads) leave those Families out, so the offer's Families
  not reached and the preview's count are only the Families still owed;
- the paused-delivery resume plan (`stewardship_delivery_family_recovery`)
  materializes nothing for them and skips an existing occurrence with the
  same reason (frozen migration 0211).

A prepared email that dispatch cancels with that reason is, like a stopped
send's, never sent again from Sent mail (see its
[reasons table](../admin-portal/spec.md#resolution-questions)).

A Family whose invitation reached it before the reminder's time but
whose reminder the stop skipped is still owed it, as before.

**The panel right after Send to the rest.** Until planning reaches each
skipped Family, its passed reminder has an unprepared occurrence (or none
yet) and the invitation's current send is no longer stopped. The panel's
held test (`send_progress._WAITING`) counts a reminder as held behind a
stopped, failed or uncertain invitation, and also while the Family's
invitation's current send is due and not stopped but not yet delivered to
it, its slot neither fulfilled nor restore-held: planning will coalesce
that reminder into the invitation. (It also counts one held behind another
reminder that a person must settle; see the link below.) So the reminder's
send is not in progress, and the panel and Stop this send follow the new
invitation send ([Family send progress](../admin-portal/spec.md#family-send-progress)).

**Example.** An invitation is due Nov 1 at 9:00 AM for 500 Families and is
stopped after 100 of them got it. Reminder 1, due Nov 8 at 9:00 AM, goes
to those 100; the other 400's reminder 1 waits behind the stopped
invitation (Held). On Nov 10 the Administrator chooses Send to the rest.
The preview says 400 Families get it, that reminders already sent are
skipped for them, and that Dates and mail schedules will show the
invitation at Nov 1, 8:59 AM instead of 9:00 AM. Once applied, the 400
get the invitation; each one's reminder 1 is coalesced into it and never
sent. Reminder 2, due Nov 15, goes at its time to every one of the 500
who has not responded, each after its invitation (a Family whose
invitation the daily limit still puts off on Nov 15 skips it). Nobody
gets a reminder before its invitation, and none of the 400 gets
reminder 1.

**What shows where.**

- **Dates and mail schedules** shows the invitation at its new time, one
  minute before the old one, still as sent; the preview says so before
  confirming. No reminder's date changes.
- **The Mail queue.** Right after Send to the rest the passed reminder's
  send is not in progress (its skipped Families' reminders count as held,
  above), so the panel shows the new invitation send, and Stop this send
  acts on it. Once planning reaches each Family, reminder 1's counts move
  the 400 from Held to Not needed.
- **Reports.** A Family's
  [Timeline](../reports/spec.md#timeline) lists its invitation when it
  was sent and no line for the skipped reminder, which never had an
  email, as for any reminder coalesced into a late invitation. The funnel
  counts Families by the emails they got, not by the schedule's date. The
  [response activity](../reports/spec.md#response-activity-over-time)
  series marks each send at its scheduled time, so the new send's marker
  sits at the invitation's time (Nov 1, 8:59 AM, beside the stopped
  send's), and its first and last delivery instants say when it went out.
- **Scheduled refreshes** are skipped only around Family emails due in
  the last two days
  ([Skipped around Family emails](#skipped-around-family-emails)), so an
  invitation sent to the rest days after its time opens no such window.
  Its last email comes days after its time, so until a reminder's send has
  been measured the estimated send length is the two-hour allowance.

**A stop carried across an email change.** A change that leaves the date
and time unchanged (a Pages and emails text change) carries the stop onto
its new revision
([Keeping a stop across an email change](#keeping-a-stop-across-an-email-change),
[#2553](https://github.com/epiphany40223/parishkit/issues/2553)). The two
fit together: an invitation's Send to the rest always changes the time, so
its revision is never carried, and a carried stop's revision keeps the
stopped one's due time, so "one minute before the stopped revision's due
time" is the same either way.

For the reminder's own time the worker, scheduler and mail-dispatch logins
read which revisions a schedule selected (`stewardship_schedule_selection`,
identifiers only).

#### An earlier reminder after a later one

A Family that a later reminder has reached, or may have, is no longer owed an
earlier one ([#4145](https://github.com/epiphany40223/parishkit/issues/4145)).
Without this rule it would come out of order whenever the earlier one gets a new
version: its text is corrected, its time is changed to one already past, or it is
sent to the rest.

- **Which later reminder counts.** The one rule of Sent mail's `later_reminder`
  ([Resolution questions](../admin-portal/spec.md#resolution-questions),
  `campaigns/restore_review.py`): another reminder of the campaign, even one
  removed since, in the same mode and Production cycle, that was delivered to the
  Family, is being sent or has an unknown delivery. If the later one failed, was
  stopped before it reached the Family, or is recorded as not sent, the earlier one
  still goes. So it does to a Family that joined later and got neither.
- **Which one is later: by the reminders' own times**, the other one's as of the
  version that reached the Family. A reminder's own time is, as for
  [a stopped reminder](#reminders-already-sent), the due time of its latest
  selected revision set ahead, or, when none was, its earliest one's, and never
  later than its current one's. So a changed text, a time changed to one already
  past and Send to the rest keep it: an earlier reminder sent to the rest after the
  later one's time overtakes nothing, and a Family it reached still gets the later
  one. A reminder moved to a time that is still ahead counts from there: moved past
  the other one, it is the later one, and goes to everyone who doesn't have it yet.
- **Of several that wait, the last by own time goes**, and the others coalesce into
  it ([missed emails](#schedule-replacement-and-removal)). So an email of the later
  reminder that still waits, for the daily limit, say, isn't replaced by the earlier
  one sent to the rest meanwhile. Activation catch-up goes by due time, as its
  database proof does.
- **Family planning** (`plan_family`) creates no occurrence for such a Family. It
  skips an existing unused one with the reason `later_reminder`, and dispatch
  cancels its unsent email, whose page says why. An email in use or not sure to
  have arrived still holds the Family's other reminders until it is settled: an
  unused occurrence of the earlier one waits too, and goes if the later one is
  recorded as not sent. As for
  a WorkGroup, activation catch-up leaves the reminder to dispatch.
- **The counts** (`send_progress`'s owed and `owed_afresh` reads) leave the Family
  out, so the panel's send finishes, and Send to the rest, the review of a changed
  text, Home's line about a stopped send and the Family's next reminder don't
  promise it. A skipped occurrence
  counts as Not needed.
- **The paused-delivery resume plan** makes nothing for it, and skips an existing
  occurrence with the same reason (frozen migration 0294).

Planning asks this in one query for each Family with a due reminder to plan, and
none for any other.

## Submission confirmation

When at least one deliverable eligible-head address exists, the final
submission transaction (live, or Testing) creates one receipt outbox row
addressed to those heads. If none exists, it creates no outbox row and records
the non-error audit action `submission_receipt_skipped` with reason
`no_deliverable_recipient`; the submission still commits.

A receipt contains no sensitive answers or credentials. Its stored UTC
submission instant is rendered in the immutable campaign timezone with timezone
abbreviation; asynchronous email rendering never assumes a browser timezone.
A delivery failure does not roll back the already accepted submission; it is
visible/retryable to Admins. In Testing, it routes only to the test recipient.
A receipt that cannot go out yet is held, not failed: dispatch looks at it again
every 30 seconds, and Sent mail says
[what it waits for](../admin-portal/spec.md#what-a-waiting-email-waits-for).

## Administrator report emails

Administrator report emails, which replaced the Daily and Weekly
Administrator digests
([#1786](https://github.com/epiphany40223/parishkit/issues/1786)), are
defined in the [report emails](../report-emails/spec.md) specification: what
a report holds, its schedule and as-of rules, its recipients and their
recheck, the shared layout and blocks, and the conversion of each campaign's
Daily and Weekly digest. They are schedules of the kind `report` and use the
durable scheduling, occurrence, fulfillment, hold, catch-up and mode routing
rules of this document unchanged; the rules below are the delivery rules
every report send shares.

Each recipient receives an individual message so addresses are not exposed
to other recipients. The generation-time recipient cohort is immutable.
Before each submission, recheck the recipient's current authority as the
report emails specification's
[resolving recipients](../report-emails/spec.md#resolving-recipients)
defines it (a portal user's Administrator or Staff role, a group's role, or
an outside address's place in the report's current recipients). Safely
cancel a revoked recipient's unsent message with `recipient_revoked`,
retaining the cancellation as an audited withdrawal of that recipient
obligation, never as delivery. A message that ended in `permanent_failure`
(a provider refusal or an Admin's
[confirmed-unsent record](../../../guides/stewardship-unsent-resolution.md))
whose recipient no longer passes that recheck can never be retried, so it
settles that recipient's obligation the same way, never as delivery. The
occurrence completes when every original recipient is accepted (including
proven earlier accepted coverage), has this guarded withdrawal, or has such
a failure. If no recipient was accepted, record
`report_email_no_current_recipients` and an `empty` fulfillment, not a
delivered fulfillment. Because the failure settles by the current recheck,
a recipient who passes it again before completion reopens its still pending
cohort, and its failed message may be retried again; recipients added later
never reopen completed historical cohorts. A failure to a recipient who
still passes the recheck holds the cohort open until an explicit retry.
Provider-submitting or uncertain messages still require ordinary
reconciliation before cancellation or settlement.

Report sends made before the conversion keep the outcome reasons they were
recorded with (`daily_digest_no_current_recipients`,
`weekly_digest_no_current_recipients`).

### Post-close reporting obligations

Archive is retired and nothing records a skip today; what follows matters
only as [archive and post-close sends](../report-emails/spec.md#archive-and-post-close-sends)
says.

The scheduler and archive-preparation workflow share a deterministic
inventory of receipt and report email obligations: every accepted live
submission's receipt, and every report send whose due time is at or before
the archive check and whose occurrence is not settled, as
[archive and post-close sends](../report-emails/spec.md#archive-and-post-close-sends)
defines. A report send due after the archive check is not an obligation:
archive lists it and cancels it. Previously coalesced slots are resolved
only when their selected replacement has completed or has itself been
explicitly resolved. A receipt's recorded no-deliverable-recipient outcome
and a report send's audited empty outcome already resolve their respective
obligations.

Archive preparation can inspect obligations without dispatching them before
their due times. Explicit skip decisions use the durable
`PostCloseMailResolution` record defined by the
[data model](../data/spec.md#schedule-revisions-and-fulfillment). Applying a
skip locks/rechecks the Campaign and affected work, records the covered
semantic slot and input coverage, marks the occurrence skipped (creating it
if absent), and cancels only safely cancellable related outbox/tasks in one
transaction. The reason is `admin_post_close_skip`; it is never counted as
delivery success. Uncertain or provider-submitting work requires existing
reconciliation first.

Scheduler creation, worker claim, schedule replacement, and archive/Return
checks consult these resolutions, so retries, new revisions, and later
unarchive/reopen cannot recreate skipped coverage. New submissions outside
the recorded coverage remain new obligations; an old skip cannot silently
cover them. A report's Send now is a distinct, audited request. The final
archive/Return recheck uses the same Campaign locking protocol as producers
and workers, preventing new obligations from racing a successful lifecycle
transition.

## Ministry leader emails

An Administrator's
[Email Ministry leaders](../admin-portal/spec.md#email-ministry-leaders)
request is the only source of these emails
([#1592](https://github.com/epiphany40223/parishkit/issues/1592)): nothing
schedules one. The request records, at Apply, the mode, the Testing
recipient in Testing, and each leader's address with their Ministries and
open request counts, worked out by the database: in Testing, the current
rehearsal's requests
([answers that count now](../reports/spec.md#answers-that-count-now)). It is delivered by the
same engine as the Administrator notices of
[critical errors](#critical-errors-and-notification) and security alerts,
under its own compiled owner:

- The scheduler finds a request with no preparation Task and queues one
  `leader_email_prepare` Task on the general worker, as it does for a
  security event.
- The worker freezes the request's addresses into a cohort under its fenced
  claim, unless the deployment mode or, in Testing, the Testing recipient
  changed since Apply: then it cancels the preparation Task instead, sends
  nothing and logs no error, and Last emailed says the email was cancelled.
  Otherwise it creates one outbox message (purpose `leader_email`) per leader,
  with its content compiled once from the request's recorded counts and the
  deployment's public address for the two links. Whether the campaign had
  opened at Apply, which
  [the wording follows](../admin-portal/spec.md#email-ministry-leaders), is
  read from the campaign's transitions since then. The recipient row keeps
  that compiled subject and bodies, so every attempt sends exactly what
  preparation compiled.
- Mail dispatch sends a request's messages in batches over one SMTP
  connection, as [below](#leader-email-batches); each message is still its
  own Task and its own submission. Before each submission it checks
  again that the address is still a user whose role is Ministry leader,
  that the deployment mode is still the request's and, in Testing, that the
  Testing recipient is still the one the request recorded; if any changed,
  the unsent email is cancelled (`recipient_revoked`), never redirected. A
  restore under review holds it, and so does
  [Pause and resume mail](../admin-portal/spec.md#live-delivery-pause)
  while the current campaign's delivery is paused: a leader email (a
  Testing one too, [#531](https://github.com/epiphany40223/parishkit/issues/531))
  stays pending and is sent after resume. Python and the outbox state
  guard both check this. While it is held, mail dispatch does not claim it
  at all (as for held campaign mail), so a long pause writes no Task
  activity; the scheduler offers it again after resume. A provider refusal for now, a sending
  limit and a stopped mail sender hold or retry it as they do
  Administrator notices, and a lost provider answer leaves it
  "Not sure it arrived": it is never resent automatically or from its
  Mail message page. An Administrator settles it from evidence there, as
  an
  [Administrator notice](#critical-errors-and-notification) is settled:
  marked delivered (`accept`) or recorded as not sent (`confirm_unsent`),
  each with its evidence note and audited
  ([#2300](https://github.com/epiphany40223/parishkit/issues/2300)). Until
  then it holds a recorded mail halt from being cleared. Applying the
  review again sends a new email, as a new message; it never settles this
  one.

A leader email belongs to no campaign (its outbox campaign is empty and its
scope is the parish), so it gets no pause hold record and is not in the
pause's held counts, and held-email decisions, Testing cleanup and the
Production transition never select it.
[Sent mail](../admin-portal/spec.md#sent-mail) lists it with every other
email ([#1562](https://github.com/epiphany40223/parishkit/issues/1562)), and
the section's [Last emailed](../admin-portal/spec.md#email-ministry-leaders) column shows each address's latest outcome in the site's current mode. Unlike an Administrator notice's, a failed or
uncertain leader email writes no System logs error; Last emailed shows it.

### Leader email batches

Until [#2417](https://github.com/epiphany40223/parishkit/issues/2417)
mail dispatch sent each leader email alone, the way it sends an
Administrator notice: about six turns on the work-order lock, and a new
private helper, sign-in token and SMTP connection, for every message.
Production sent about 15 a minute, so 66 leaders took more than four
minutes, the rate the [bulk Family send](#bulk-family-send) had before it
batched. Leader emails now use the bulk Family send's batches, with the
same limits, under the leader email owner:

- **Who drains.** Only a hint for a Ministry leader email starts a leader
  drain, with the hinted email first. It takes only due leader emails,
  never Family mail, and no batch of a Family drain takes a leader email. In
  both drains
  [other due mail](#bulk-family-send) has its turn before each batch: a
  leader email that comes due during a Family send goes out alone then. Every
  email of a request is prepared at once, so a drain that finds nothing due
  returns to its queue at once instead of waiting for more; one whose batch
  took nothing because every email it tried was refused goes on to the
  next due emails. After the drain the hinted Task runs on the per-task
  path if no batch took it, as for Family mail.
- **Batches.** In one work-order transaction, a mail consumer claims up to B
  leader emails (`bulk_send_batch`, the bulk Family send's setting) and
  commits each as `submitting`, ending early at the same 0.75-second
  lock-hold budget. Each email gets the per-task path's claim admission and
  submission checks, unchanged: still a Ministry leader user, the request's
  mode and, in Testing, its Testing recipient, a complete cohort, no
  restore under review and, for a Production email, no
  [pause](../admin-portal/spec.md#live-delivery-pause). It is sent with
  exactly the content preparation kept. An email any check refuses, holds
  or would cancel rolls back to its savepoint untouched; the per-task path
  then cancels, holds or sends it as it always has.
- **Sending.** The consumer then sends the batch one email after another,
  outside any transaction, over one private helper with one sign-in token
  and one SMTP connection: the weekly report helper in the batched helper's
  session mode, with
  [the same certainty rules](#sending-through-the-workspace-smtp-relay) (a
  helper that ends before it reports `DATA` leaves the email definitely
  unsent, and one that ends after leaves it uncertain). Provider
  deadlines, the launch cutoff and the lease margin are the bulk Family send's, and the cutoff, a deadline
  shortfall and a helper stopped at the lease margin are logged as
  timeouts.
- **Checks before each send.** Just before each email the consumer checks
  the leader mail circuit and, without the lock, the per-task path's
  submission checks again: restore review, pause, mode, Testing recipient,
  role and the active configuration. Once one email meets Google's daily or
  rate limit, the consumer launches no more leader emails until the limit
  has passed: the rest of its batch is held and its drain ends, as in the
  bulk Family send. An email not launched is recorded as definitely
  unsent, as a hold: it spends none of its attempt budget, and its Task's
  next hint batches it again; a batch leaves one that can no longer be
  sent, and the per-task path then cancels it.
- **Outcomes.** Every outcome is recorded, and every Task settled, in
  budget-bounded transactions before the next batch, with the per-task
  path's outcome rules: a limit or outage defers it as a hold, a lost answer
  leaves it "Not sure it arrived" and it is never resent automatically.
  Go-live does not wait for leader emails, and a Testing email may not be
  retried once the deployment is in Production, so an unsent email whose
  deployment mode changed since it was prepared (on either path) is
  recorded as failed, definitely unsent, as Family mail is, never left
  for recovery to mark "Not sure it arrived". A
  consumer that dies after the `submitting` commit leaves at most one batch
  uncertain; recovery records each `delivery_unknown` once its lease and
  deadline pass. A database that drops out meanwhile is waited for, as in the
  [bulk Family send](../operations/spec.md#kept-mail-connections).
- **Unchanged.** Replaying an Apply queues nothing more. Testing routing,
  Last emailed, Outgoing mail, Sent mail and the audit read the same rows.
  Leader emails count toward the daily sending limit's last-24-hour total
  as before, and, like Administrator notices, Stewardship's own Family cap
  does not hold them. With the per-message transport fallback there is no
  session to batch over, and each leader email is sent alone, as before.

## Exports and graph rendering

Large CSV/XLSX/PDF/PNG requests create export jobs. The request stores report,
filters, sort, selected IDs, source snapshot, browser timezone, requester, and
authorization scope. The worker rechecks scope before querying and again when
the file is downloaded. Creation and worker claim also use the export
admission check, which refuses an export while
[other campaign work](../reports/spec.md#shared-report-behavior) holds changes.

An export job is requester-scoped report work, not Admin-only operational
background work. Staff and Ministry leaders may view, cancel at a safe point,
and download their own authorized export jobs; leaders remain restricted to the
recorded Ministry scope. Admins may view every export job. No requester gains
access to refresh, delivery, publication, purge, backup, or another user's job
through the export status interface.

Files are written atomically below `<root>/reports`, have opaque names, and use
the owner-only directory/file/temporary-file permissions defined by
[runtime storage](../operations/spec.md#runtime-storage). A file is
point-in-time: it can be downloaded for a short window, and when the export
ends cleanup deletes it and the request's saved capture and pins, as
[point-in-time exports](../operations/spec.md#point-in-time-exports) defines;
nothing regenerates it. A render reads the request's capture, except that an
Campaign Family directory file's head emails may come from the
current ParishSoft data, and the file says so (see the
[Campaign Family directory](../reports/spec.md#campaign-family-directory)).
Files are served only through an authorized application response. A short-lived
single-use download grant authorizes that application response, never proxy
file access or an internal-redirect handoff. Caddy has no export-storage mount.
The application holds the [campaign read guard](../data/spec.md#campaign-read-guards)
through the complete download response, including streaming, so export file
cleanup cannot race an admitted download: before it removes a file, it waits
for that guard's readers to finish.

### Export cleanup recovery

Artifact cleanup retries are bounded. Exhaustion records a durable CRITICAL
operational signal with the failed task transition; admission checks alone
must not emit that signal. Cleanup keeps requests, receipts and audit
history; it deletes the file, the request's saved capture and its
calculation pins when the export ends, as
[point-in-time exports](../operations/spec.md#point-in-time-exports) says.

After repairing the cause, an Admin can retry the latest failed cleanup run
from its background-task detail page. The CSRF-protected POST is replay-safe
and selects the same canonical cleanup root, never an unrelated task or a new
unbounded automatic retry series. Older task pages link to the latest run and
do not offer a stale retry form. Staff and Ministry leaders cannot use this
operational action. Conflicting or invalid form submissions show a safe HTML
recovery page with a task-detail link; unrelated internal failures report
unavailability, not a retry conflict.

## ParishSoft publication

Not in use yet: publication is ADM-09
([#528](https://github.com/epiphany40223/parishkit/issues/528)), run from
the [Update ParishSoft](../reports/spec.md#update-parishsoft) page
([#1688](https://github.com/epiphany40223/parishkit/issues/1688)), and it
ships switched off, so until the Administrator turns it on census changes
reach ParishSoft by hand from the
[Census changes](../reports/spec.md#pending-census-changes) page.

Publication runs on the worker's source queue (the low-concurrency
ParishSoft consumer refresh uses) and uses the same `SourceMutationLease` as
refresh. Preflight and execution are separate task types with one durable
plan version, and only the web login creates either:

- `census_publication_preflight`, queued for an Administrator, reads each
  affected Member without the lease and records the plan; its request key
  makes a repeat the same task and plan. A read the gateway cannot make at
  all fails it with no plan; one Member's failed read blocks that Member.
- `census_publication` runs one confirmed plan. The Administrator's
  confirmation queues it in the same transaction, and at most one run of a
  plan is unfinished at a time.

Both tasks, and the web calls that queue them, refuse while the deployment's
`parishsoft_publication` setting is off. The audit records who asked for each
preflight and rerun, and when, and why a task was refused: the setting off,
the contact read not confirmed yet, or another refusal, each its own event
type. A run that ends with an error is
abandoned and retried on the same plan, at most three runs; after that, or
after a refusal, an Administrator may rerun that plan while it still has an
unfinished entity. A rerun reads before each PUT and never repeats a write
that landed. A changed decision/source after preflight invalidates the plan
and requires a new confirmation. Execution owns and heartbeats the lease
through final ParishSoft verification, releases it, and then, when it
published at least one entity, requests the final full refresh as the
[data workflow](../data/spec.md#review-and-publication) says, which claims
the lease normally. The preflight also marks already-matching changes in a
Production-mode plan (frozen migration 0112): `published`, Updated in
ParishSoft with nothing written, since #1890 (forward migration 0159,
provisional), `resolved_upstream` before it.

Writes use shared v2 `PUT` contact primitives, expected-tenant guard, a PUT
body holding only the changed fields (the
[data workflow](../data/spec.md#review-and-publication), step 6), idempotent
retry, and read-after-write verification as specified in
[data reconciliation](../data/spec.md#review-and-publication).
Progress is per entity, not merely per field. Partial success is explicit and a
retry selects only failed/still-applicable entities.

## Critical errors and notification

Every error is durably logged. CRITICAL means timely Admin attention is needed,
including:

- database integrity/unavailability or inability to persist accepted work;
- repeated source refresh failure, or ParishSoft data older than its
  [schedule allows](../operations/spec.md#parishsoft-data-age-and-connection)
  (allowing more time while a
  [Family send holds refreshes](#daytime-refreshes-wait-for-a-bulk-family-send));
- wrong ParishSoft organization or implausible destructive source change;
- systemic mail failure during a due campaign occurrence;
- scheduler/worker health preventing due work (judged for a
  [bulk Family send](#late-work-during-a-bulk-family-send) by the send's
  progress);
- sustained distributed administration-login or Family-code guessing abuse;
- publication ambiguity after an external write;
- exhausted Production-transition cleanup;
- failed backup beyond RPO;
- a server that cannot [update itself](#the-servers-updates), or no longer
  looks for updates;
- a server [disk](../operations/spec.md#free-disk-space) that is low;
- [mail that nothing sends without a person](#mail-that-waits-for-a-person):
  go-live's mail preparation failed for good, or email of a send failed
  before it was sent; or
- purge inconsistency/exhausted cleanup.

The scheduler and the worker make these notifications, and the database holds
them, so none of the three can report its own end. That is told from outside,
by a monitor that asks
[`/status`](../operations/spec.md#status-for-an-outside-monitor)
([#3764](https://github.com/epiphany40223/parishkit/issues/3764)).

One WARNING is told too, once:
[many Families lost in a refresh](#families-lost-in-a-refresh). Every other
WARNING is only a line in System logs or on System health.

CRITICAL events create deduplicated notification occurrences to current Admin
email addresses and optional Slack. Repeated identical events while an episode
stays open update its occurrence count, and a repeat notification goes out
only once its gap has passed, rather than storming. Recovery sends one
resolved notification where useful; [How an incident ends](#how-an-incident-ends)
says when.

Repeats back off (#2986). The gap before an open episode's next repeat is its
age at its last notification, at least the configured suppression window
(`suppression_seconds` in the
[operational policy](../../../guides/stewardship-operational-alerts.md#operational-policy-configuration),
15 minutes by default) and at most 24 hours. With the default, repeats go out
15 and 30 minutes and 1, 2, 4, 8, 16 and 32 hours after the episode opened,
then once a day. For an episode that escalated from WARNING the backoff
counts from its first observation, not from the escalation, so its first
repeat can wait as long as its silent WARNING period did, at most 24 hours.
No setting restores a fixed cadence. The opening notification, an escalation
from WARNING to CRITICAL and the resolved notification are unchanged.

Overdue ParishSoft data (`source_stale`) skips a due repeat while an open
refresh failure (`source_refresh_failed`), its usual cause, has sent a
notification within that repeat's gap, so the two do not double up; it still
opens and resolves with a notification. A refresh failure notifies again only
on another final failure, and its recovery is not checked while data is
overdue, so a failure that has gone quiet holds nothing: every gap carries a
reminder from one of the two.

The episode state trigger (`stewardship_ops_incident_state_v1`, frozen
migration `0226_alert_repeat_backoff.sql`) decides both rules from the times
episodes already store (first observation and last notification), and the
pure policy (`repeat_gap` and `observe_incident` in
`jobs/operational_policy.py`) decides the same, so an episode already open
when the migration commits follows the new rules at its next observation.

A backup key change (`backup_key_changed`) is announced once (#2637): its one
notification is the opening one, or, for a key applied in the portal, which
opens as a WARNING, the escalation. Its episode stays open for the two-day
key-change window as a reminder, observed every collection, so it never
repeats and its end sends no resolved notification. Each further change is
announced once too: a backup that changes the key again after the open
episode was first seen resolves that episode, silently, and opens a new one
(`jobs/backup_health.py`). The new episode opens at the level every change
still counting calls for, the level each later collection observes: CRITICAL
while any of them, the new one or an earlier one nobody confirmed, was not
made in the portal; so it is not escalated minutes later. An Administrator
who has opened the newest backup with the kept private key confirms it on the
[Backup encryption key](../admin-portal/spec.md#parish-and-integration-configuration) page,
which covers every change whose backup completed no later than that backup,
whatever key each switched to, and ends the episode at the next collection; a
later change still opens a new one. The database's episode
state and notice triggers (`stewardship_ops_incident_state_v1`,
`stewardship_ops_incident_notice_v1`, frozen migration
`0214_backup_key_change_once.sql`) decide this from the episode's kind, so an
episode already open when the migration commits sends nothing more either.
[Families lost in a refresh](#families-lost-in-a-refresh) are told once as well,
and so is [a clock that was set back](#the-servers-clock-was-set-back), which does
send its resolved notification.
Every other kind keeps its backed-off repeats, and its resolved notification
unless it [ends by quiet](#how-an-incident-ends); the two about [the server's updates](#the-servers-updates) and the two about
[mail that waits for a person](#mail-that-waits-for-a-person) wait a day
between repeats.

CRITICAL and other privileged operational notifications follow the
[operational routing exception](#mode-routing), including while the deployment
is in Testing or restore review.

### How an incident ends

Most incidents end when a health check sees that the problem is over. Those
that start from a CRITICAL log entry alone have no such check, and end as
follows ([#3766](https://github.com/epiphany40223/parishkit/issues/3766)).

- **By quiet.** `task_failed`, `storage_integrity`, `system_failure` and
  `retry_refusal_unrecorded` end six hours after their last failure (decided
  2026-12-27). Nothing proves that the cause is gone, so no resolved
  notification goes out, System logs reads "Ended", never "Recovered", and the
  [critical-problems banner](../admin-portal/spec.md) does not call it ended.
  The next failure opens a new incident and alerts at once.
- **By proof, with the resolved notification.** `backup_key_unusable` ends when
  a backup has finished since the newest refusal's log entry.
  `production_cleanup_failed` ends when no go-live has a cleanup left to finish:
  it finished, or the go-live was stopped. A Retry alone ends nothing.
- `family_submit_failed` ends as [A Family's submit that
  failed](#a-familys-submit-that-failed) says.

`backup_key_unusable` and `retry_refusal_unrecorded` are kinds of their own, so
that neither alert is held back by an unrelated `system_failure`, which any
other CRITICAL entry without a kind opens.

**A failure in the pause between repeats is told.** An alert repeats only when
it is observed again, so a single failure soon after an alert used to reach
nobody. For the kinds above, which nothing observes again by itself, it is told
as a repeat once the pause is over or, for a kind that ends by quiet, just
before it ends. That is one notification for the whole pause, however many
failures it held, with the time of the last one. A failure more than two days
old, after a long stop, is no longer told. The other kinds are observed again while they last, or have
a rule of their own ([mail](#when-the-provider-keeps-refusing-the-emails),
[the clock](#the-servers-clock-was-set-back)).

There is no timer of its own: the operational collector (once a minute) decides
all of this in `jobs/incident_ends.py` and `backup_health.end_key_unusable`,
each in a savepoint, so a fault holds back no alert. It ends the quiet incidents
before it takes in new entries, so that a failure after a long stop opens its
own incident, and tells what a pause held back after the health checks. Each
entry has a savepoint too: one that cannot be taken in is tried again every
minute, with one ERROR entry a minute, and holds back nothing else: a run takes
in the 50 oldest entries and, when one of them fails, the 50 newest as well.
Only while all of those fail too must another entry wait. After a
clock that ran ahead is put back, an open incident stands still until the clock
has passed its last failure; only that kind's repeats wait. The
rules are `QUIET_KINDS`, `QUIET`, `TOLD_LATER_KINDS` and `reminder_due` in
`jobs/operational_policy.py`. The state trigger holds the same lists and times,
and refuses the reminder (the incident action `remind`) before its time; the
notice trigger sends nothing for a quiet end (frozen migration
`0283_incident_ends.sql`). `stewardship_ops_log_receipt_binding_v1` checks which
kind each entry opened, against `operational_sources.EVENT_KINDS`. It also takes
the two newer kinds' entries as `system_failure`, as the release before files
them, so that this release's schema never silences an older one's alerts.

Each incident alert, opened, repeated or resolved, ends in email and in Slack
with a link to the Admin page to open
([#3766](https://github.com/epiphany40223/parishkit/issues/3766)): "Open
System health: …". It is the last line, after the facts. Each kind has one
fixed page, or a fixed part or filter of one, in `PAGES` of
`jobs/operational_content.py`: a page that opens and shows the problem in the
state the site is in when the alert goes out. In Slack the bare address stays
readable. `web_unhealthy` has none, because
the site does not answer, and neither has
[the server's own notice](#the-servers-updates) of a failed update, since the
site may be down. The link holds only the deployment's public origin, never a
request's host, and that fixed page: no Family, name, identifier or token. A
missing or unusable origin drops the link and nothing else; it never holds,
refuses or repeats an alert. The link is added when the message is built for
sending, so the copy kept in the database, which SQL compares byte for byte,
has none.

**An alert's words fit the page it links**
([#4195](https://github.com/epiphany40223/parishkit/issues/4195)). The kinds a
parish is likely to get have a text of their own (`INSTRUCTIONS`): what still
works, and what to do on that page. It must be true in every state of the page,
so it names a control only if the page always offers it. The one exception is a
[restore review](../../../guides/stewardship-operational-alerts.md#the-link-in-each-alert):
alerts go out, but some of their pages don't open until it is released. A
ParishSoft refresh that failed or is late waits until the emails to Families are
sent, so its alert says so. One that failed also names Go live, for whoever is
going live: the next scheduled refresh doesn't help an open go-live, whose Prepare
step waits for a person
([#4457](https://github.com/epiphany40223/parishkit/issues/4457)). The sentence is
true at any time, so the alert doesn't ask whether a go-live is open.

The alert about a failed deletion of the Testing data
(`production_cleanup_failed`) comes while a go-live waits for a person
([#4488](https://github.com/epiphany40223/parishkit/issues/4488)). It says to
choose Retry once, if Prepare offers it, and to call the IT person if the
deletion fails again. Prepare offers no Retry while a retry runs, when a new
test email is needed or once the campaign has ended, and says so. The
alert also says, as Prepare does, that no invitation email has gone to any
Family: only a draft in Testing mode is cleaned, and a campaign that came back
from Production never reached its start, before which no invitation is made. Only
a restored backup from before the invitations would not know of them. The alert
doesn't say that nothing has gone out, since letters may have.

**An alert also says whether Families are affected, and who can help**
([#4257](https://github.com/epiphany40223/parishkit/issues/4257)). Late work
(`scheduler_lag`) may be the emails of a send, or something else; its alert
links Mail queue and names Remaining there, since that also counts the emails not
prepared yet, as the tiles above it do not. It says when to call the IT person:
not for a pause or a sending limit, which the page names. While Valkey
doesn't answer (`limiter_unavailable`), Family codes and every new Admin sign-in
are refused and emails may wait; the links in emails work, and whoever is signed
in stays so (only Open form fails too). Refused links count as failed Family
sign-ins, so `family_abuse` can be the parish's own Families. The words of `limiter_state_lost`, `admin_abuse`,
`family_abuse` and `storage_integrity` (titled "Report figures did not verify", as
on Home) say that nothing needs to be done, and what would change that. An
alert names a guide by its title and section, never a command, since the
command needs the names of the site. An alert calls the one who can help what its
page, or that page's help, does: the alerts about mail that couldn't be prepared
(`mail_preparation_failed`) and about emails of a send that failed
(`send_emails_failed`) say "your IT person", as Production activation and Sent
mail's help do ([#4493](https://github.com/epiphany40223/parishkit/issues/4493)).
So does the alert about a failed task (`task_failed`), whose pages name nobody.
Where the page says "server operator", as System health does of backups and the
clock, the alert says "server operator".

Any other kind says
"Administrator attention is required. Open … for details.", and at its end "This
condition has recovered. Open … if follow-up is needed.", with the page's name.
`web_unhealthy`, which has no link, names System logs at its end.

**A change of words never holds up an alert.** The outbox takes an alert only
with the text that SQL makes of it. An alert recorded or queued before an upgrade
is rendered again when it is sent, so it goes out with the new words. A release
never runs on another release's schema: every service checks that when it starts,
and after a migration the way back is a
[database restore](../../../guides/stewardship-deployment-runbook.md#rollback).
As a second safeguard, `stewardship_ops_render_matches_v1` also takes the texts
that frozen migrations `0297_alert_words.sql`, `0299_alerts_cure.sql`,
`0305_resolved_words.sql`, `0306_clock_and_alert.sql`, `0309_cleanup_alert.sql` and
`0310_it_person.sql` replaced, for the same notice and facts, and
`stewardship_security_render_matches_v1` those of a security notice before 0299.
Slack messages are not compared.

**The mail alert** (`mail_provider_unavailable`) has one text for every cause
([#3791](https://github.com/epiphany40223/parishkit/issues/3791)): "Email
sending failed", then "Email to Families may have stopped. Open System health:
its Mail tile says what happened and what to do." It says "may" because the
fault of a leader email or a security notice raises it too, and stops no email
to Families. Its resolved notice never says "recovered". After a halt the alert
ends only when
[Family email flows again](#when-the-provider-keeps-refusing-the-emails), but
emails can still wait for another reason, such as a pause: "The mail service
answers, but email to Families may still be stopped. Open System health: its
Mail tile says whether it is, and what to do. If an email failed meanwhile, it
is not sent again by itself: Sent mail lists it under Failed." This last
sentence is there because many stop looking once the alert is over, while a
Family whose invitation failed gets no reminder either
([#4433](https://github.com/epiphany40223/parishkit/issues/4433)). It says "if"
because an outage alone normally fails no email, and names Failed, not Needs
attention, because that choice leaves out a leader email or a notice that failed.
A corrected text sends the Families still owed it a new email; the old one stays
under Failed. An email that is Not sure it arrived is left out, since the "review
needed" count on every Admin page already asks for it. An alert that waited for
its sending during an upgrade goes out with the new words.

Times in operational alerts (first and latest observation, in email and
Slack) and in security alerts ("When") follow the
[UX date and time rules](../ui-conventions/spec.md#dates-and-times), never UTC
(#967), using the parish profile of the configuration routing the alert.
Every applied configuration has exactly one profile, so there is no fallback
zone, and no alert routes before setup. Alert times show minutes, not seconds.
The outbox admission recompiles each alert in SQL and compares it byte for
byte, so the SQL twin (`stewardship_alert_time_v1`, frozen migration
`0043_alert_local_time.sql`) renders the same text for every date format.

Slack delivery failure is logged and cannot mask the original error. If email
itself is failing, the system does not recursively create email-failure alerts;
Slack/logs remain. Sensitive values and full free text never enter Slack.

**Alerts that waited for mail**
([#4434](https://github.com/epiphany40223/parishkit/issues/4434)). A problem that
lasts while no email goes out records an alert, its repeats and its end, and all of
them wait. Then each person gets only the newest email of the incident.

- **Newest first.** While a later alert of the same incident to the same address is
  about to go, the mail process doesn't take the older one: that uses no try and
  writes nothing. "About to go" means that its notice is fully prepared and its email
  is being sent or is due within 12 minutes, the usual wait between two tries.
- **Cancelled only after an arrival.** The older email is cancelled, with the reason
  `later_alert`, once the later one is `delivered`, which never changes back. The
  outbox's guard (`stewardship_ops_dispatch_write_v1`, frozen migration
  `0307_newest_alert.sql`) asks for the same.
- **If in doubt, it goes.** A later one that was refused for good, was cancelled, is
  Not sure it arrived, has a task that ended, waits longer (as at a sending limit) or
  is not prepared yet holds nothing back. So sometimes both arrive, but no alert is
  lost.
- **The end replaces the others too.** The RESOLVED email says by itself what was
  wrong, since when ("First observed") and how often, so nobody misses that there was
  a problem. An incident that ends without a message keeps its last alert.
- **An email that is being sent, or is Not sure it arrived, is left alone.** The
  notices' own numbers (`incident_version`) order them, never a time, so a clock that
  was set back changes nothing.
- Each incident is judged alone, as is each address. Slack keeps
  [its own order](#critical-errors-and-notification) and posts every alert, and
  security notices all go out.

The cancelled email shows in Sent mail as "Not sent (cancelled)", and
[its page says why](../admin-portal/spec.md#outcome-panel). It counts nowhere as
failed or as needing attention. The rule is `_gives_way` and `_overtaken` in
`jobs/operational_owner.py`.

**A Slack alert waits for an outage and is posted once**
([#4274](https://github.com/epiphany40223/parishkit/issues/4274)).

- **What counts as not sent.** Only a failure before the request can have left:
  the name lookup, the connection, TLS or the check of the certificate. Where the
  attempt stood decides, not the kind of error. The helper that posts reports
  once the secure connection stands, right before the first byte of the request,
  and doesn't post if it can't; a helper that ends without a report sent nothing,
  by the [rule for mail helpers](#sending-through-the-workspace-smtp-relay).
  After the report, a broken connection or a missing answer is "unknown" and
  is never posted again. A refusal that Slack documents is not sent either.
  This holds for alerts, the Slack test of the setup wizard and
  [the server's own notice](#the-servers-updates).
- **Tries.** An alert has five, with pauses that double from 30 seconds; the
  database admits no sixth. After a try that was not sent, the worker first makes
  a connection that carries no request. If that fails, the turn records and uses no
  try, and the next pause is longer, up to ten minutes. So an outage normally costs
  one try. An alert that can't reach Slack and was raised more than a day ago has
  failed: the email has told the same by then. An alert behind it in the queue
  still gets one try of its own.
- **Order.** Alerts are posted in the order they were raised, whatever they are
  about. Only the oldest unfinished one tries or looks for a connection; the
  others wait, using no try, and come back shortly after its next turn, or in 30
  seconds if that is later. So one connection speaks for the whole queue, and the
  queue empties within minutes once Slack is back. If Slack refuses the bot token,
  each alert fails in its turn, after its five tries (about eight minutes), and
  System health shows it from the first one.
- **RESOLVED** is cancelled if none of the earlier alerts of its incident can have
  reached Slack. If one may have, it is posted.

An alert or security notice email whose provider answer is lost stays
`delivery_unknown` and is never sent again, automatically or by an
Administrator. An Administrator settles it from evidence on its
[Mail message page](../admin-portal/spec.md#outcome-panel): marked
delivered (`accept`) or recorded as
not sent (`confirm_unsent`), each with its evidence note and audited, as
the [delivery resolution](#family-invitations-and-reminders) of any email
([#2295](https://github.com/epiphany40223/parishkit/issues/2295)). Until
then it holds a recorded mail halt from being cleared, as every unsettled
`delivery_unknown` email does.

**`retry_idempotent` is reserved.** The outbox vocabulary has a
`retry_idempotent` action (an uncertain send that a provider contractually
guarantees can be retried without a duplicate), but no provider supports it
yet: the Workspace SMTP adapter never supplies that guarantee, and no
dispatch owner writes the action, so no email can be in `retry_wait` after
one. The mail sender's database write refuses it, and a test pins both that
refusal and that `finish_submission`'s outcome map never produces it
([#2371](https://github.com/epiphany40223/parishkit/issues/2371); the
[pause review ledger](../../../guides/stewardship-delivery-pause-reviews.md)
records the same scope). A message in that state could not be settled: the
guard refuses `cancel_unsent` and `prepared` after it, so only a live task
resubmitting it would move it, and the [delivery
resolution](#family-invitations-and-reminders) answers could not reach it,
open campaign or closed. A future provider that supports idempotent
retries must therefore first add a way to settle that state. The option
deferred until then: recovery moves an exhausted idempotent retry to
`delivery_unknown` (a guarded `retry_wait` to `delivery_unknown` edge, only
after `retry_idempotent` with a terminal root task), so the existing
evidence answers apply.

### Unresponsive web server

Docker restarts a container only when its process exits, and a failing
container health check alone restarts nothing
([observability and health](../operations/spec.md#observability-and-health)).
A web server that keeps running but stops answering would otherwise go
unnoticed (#392 L1). The application has no Docker socket, by design, so it
cannot restart web itself; it raises the alarm instead.

Once a minute the owned scheduler asks each web replica (`web`, `web-1`, …)
for `/health/live` over the backend network, with a 3-second socket timeout,
`Host: 127.0.0.1`, no proxy and no redirects. The scheduler joins only the
backend network, so `web` always resolves to the address web's
internal-request rule admits. The request runs in one background thread, so
the scheduling loop never waits on HTTP; a later pass records the finished
result in the singleton `stewardship_web_health` row. A minute fails when
any replica times out, cannot be reached, or answers anything but 200 `ok`.
Only one probe thread exists, even if one hangs. A probe still running when
the next minute starts, at least 10 seconds per replica (at most 50) after
it began, fails that minute, and each later minute until it ends; a hung
probe thread is cleared by restarting the scheduler, not web. Every timeout
records a `task_timed_out` entry naming `web_probe`, its limit and the
elapsed time.

The row's trigger counts consecutive failed minutes. A second result within
30 seconds is dropped, so the scheduler waits to start a minute's probe until
30 seconds after the last result; after a slow pass, that minute's probe
starts later in the minute. A result more than 150 seconds after the
previous one, or before it (the database clock stepped back), starts a new
run. From the third failed check in a row, a minute apart, each failed check
writes one CRITICAL `web_unhealthy` entry saying how web failed, its HTTP
status if it answered, and how many checks in a row. Operational intake maps
it to the `web_unhealthy` incident ("Web server is not responding"), which
follows the [critical error and notification](#critical-errors-and-notification)
path: the Admin critical-events banner ([logs](../admin-portal/spec.md#logs)),
the alert email and Slack. The alert tells the Administrator to try both sites
and, if one does not open, to call the IT person, for whom it names step 4 of
[Outside monitor](../../../guides/stewardship-launch-runbooks.md#outside-monitor).
While the incident
is open, intake resolves it after five minutes of passing probes, unless a
`web_unhealthy` entry is newer than the first of those passes or has not
been taken in yet. A web server that keeps failing and recovering opens and
alerts again each time; there is no cooldown unless the Administrator asks
for one.

### A Family's submit that failed

When a Family's Submit ends in an internal error, such as the database
refusing the response, the Family sees that it did not go through and
nothing is saved, so Administrators are told
([#3317](https://github.com/epiphany40223/parishkit/issues/3317)). A stale
form, a validation error, an ended session and a closed campaign are
ordinary refusals and record nothing. Neither does a Submit whose
[wait for the work order or a settings change](../parishioner-portal/spec.md#form-state-and-navigation)
ran out, which is logged as a timeout, a browser that goes away
while sending its answers, nor a Member the form cannot use, which has its
own entry (`source_member_unusable`).

Web records the failure after the submit's own transaction has rolled back
(`responses/submit_failures.py`):

- one ERROR `family_submit_failed` line in the process log for every failed
  submit: the route, the failure's category, the error's class, the
  database's error code (SQLSTATE), the Family DUID and the mode;
- one CRITICAL `family_submit_failed` entry with the same facts (schema
  `family_submit`), the one entry web may write at CRITICAL (frozen
  migration `0248_family_submit_failure.sql`).

Neither holds an answer, a name, an address or the error's own text. A
Family has one entry for each mode while its failure is current, however
often it tries, so no Family can flood the log, the incident or Slack. A
failure with no admitted Family has its line only. Recording never changes
the Family's answer or the first error: a fault in it, or its 2-second
statement and 1-second lock limits (`submit_log_write`), is logged to the
process log, and a database that is not available is not asked again.

Operational intake maps the entry to the `family_submit_failed` incident ("A
response from a Family was not saved in full"), which follows the
[critical error and notification](#critical-errors-and-notification) path.
The alert says what to do and names no Family; its subject and its Deployment
mode line say when the deployment is in Testing. Home's critical-problems
banner and [System health](../admin-portal/spec.md#system-health-page) show
the problem, and System health names the Family. The deployment has one such
incident at a time: its occurrences count entries, not tries.

A failure is current until the first of: the Family submits successfully in
the same mode (not for a
[response kept without its Ministry changes](#a-response-kept-without-its-ministry-changes)), an Administrator acknowledges its entry in the banner, or the
entry is a day old (the banner's window). Intake ends the incident when no
failure is current, and an entry whose incident has ended is never current
again, even when go-live removes the test response that settled it. A Family
that fails again after that is recorded again.

One SQL function holds that rule for web (System health, and whether a Family
already has a current entry) and for intake:
`stewardship_current_submit_failures_v1`, a narrow definer function that only
the web and general worker logins may call. It returns each current failure's
Family DUID, mode and time, and nothing else, since the worker cannot read the
log's context.

#### A response kept without its Ministry changes

A Family can send a new address, a pledge and a Ministry together. If the database
then refuses only the Ministry part, the rest is kept
([#3307](https://github.com/epiphany40223/parishkit/issues/3307); Administrator,
2026-12-16). Nobody knows of a way to reach this: the
[rule for a submit](../review-pipeline/spec.md#ministry-requests-at-a-submit) asks for
nothing the database refuses. It is for a fault nobody foresaw.

- **Only that refusal.** The refusal must come from the guard of a Ministry request's
  row, which PostgreSQL names in the error. A deadlock, a timeout, a lost connection,
  any other check and a fault in the application lose the whole response as above.
- **What is kept.** Everything else in the response: the other answers, their changes,
  the receipt and the Family's place in the counts. No Ministry request is made, changed
  or ended, not even those the rule had already dealt with. The stored answers still
  hold what the Family chose.
- **Who is told.** The same line, entry, incident and alert as for a failed submit, with
  the route `family:submit:ministry` (frozen file 0251). System health and the log entry
  say that only the Ministry changes were lost. The entry is separate from that of a
  submit that failed whole, so neither hides the other; when one Family has both, System
  health says so.
- **What Staff do.** They ask the Family, then add what is missing and ignore what it no
  longer wants in Ministry requests. Add takes a Member in ParishSoft only, so for a New
  Member they use Open form.
- **When it ends.** An Administrator acknowledges it, or it is a day old. A later submit
  does not end it, because the Family may not have chosen those Ministries again.
- **If the entry cannot be written,** the response is kept all the same, the process log
  says why, and the reply says that nobody was told, so the page does not claim it.
- **The Family** is told on the
  [thank-you page](../parishioner-portal/spec.md#review-and-submission). Its next form shows the
  requests as they stand, so it can choose again, and that submit asks again.

### Mail that waits for a person

Two alerts tell Administrators of mail that nothing sends any more unless a
person acts. Operational intake, in the general worker, judges both once a
minute from what is stored (`jobs/failed_send_health.py`). Nothing is written
where mail is prepared or sent, and neither needs a log entry.

- **`mail_preparation_failed`**, "Preparing mail after going live failed"
  ([#3724](https://github.com/epiphany40223/parishkit/issues/3724)):
  the [activation catch-up](#activation-catch-up)'s task has used its last
  try, so every invitation, reminder and report email is held.
  - It alerts at once, and again once a day while the task stays failed.
  - After Retry it is neither repeated nor ended while the new run is tried.
  - It ends once the catch-up completes, or no longer belongs to the current
    campaign in Production.
  - It links Production activation, which has Retry.
- **`send_emails_failed`**, "Email of a send failed before it was sent"
  ([#3734](https://github.com/epiphany40223/parishkit/issues/3734)):
  an invitation, reminder or report email
  [failed before it was sent](../admin-portal/spec.md#emails-that-failed-before-they-were-sent),
  or its own preparation failed for good, so that no email exists. A fault
  common to all Families would stop a whole send that second way.
  - **One alert, then one a day.** It alerts at once, and again once a day
    while such an email is left, however many there are and of however many
    sends. #3734 asked for one alert per send. Once a day is simpler, and an
    email that somebody overlooked is not forgotten. A further send that fails
    while the alert is open is so told within a day.
  - **It ends 30 minutes after such an email was last seen.** That is longer
    than the automatic tries after a Retry take, at most about 22 minutes.
    Emails that are tried again at once and fail again then keep one alert
    open, and don't send opened and resolved in turn. A failure after the end
    opens a new incident.
  - It ends at once when the campaign goes live or back to Testing, so that a
    failure of the new mode has an alert of its own.
  - It links Sent mail's emails that failed before they were sent, which offer
    Try again now, and its words name that same Delivery choice, Failed (before
    it was sent) ([#4433](https://github.com/epiphany40223/parishkit/issues/4433)).
    The System health row links the same list, where [many are tried again at
    once](../admin-portal/spec.md#sent-mail-bulk-actions). Its words, and the
    System health row, also name Background work: an email that was never made
    is not on Sent mail, and its failed task has the Retry.
  - Its words name that way to try many again at once too, once the cause is
    fixed ([#3938](https://github.com/epiphany40223/parishkit/issues/3938)). One
    text serves every such alert, in Testing as in Production, by email and in
    Slack. Changed words never repeat an open alert: only its kind and times
    are compared.
  - **What nobody can try again is not counted**: a Family that has answered,
    can no longer be emailed or has the message by another email, a campaign
    that has ended, or a schedule or rehearsal that has been replaced. Nor is
    a report's preparation that failed before it chose which send to make, once
    a later one of the same report is complete: the scheduler made that one for
    the same dates. Such an
    email neither opens the incident nor keeps it open. A pause passes, so an
    email that failed counts while mail is paused. So does a report email after
    the campaign's end, which can still be sent.

**Not judged.** Mail held by a pause, Stop this send, a halted sender or a
reminder's wait for its invitation has no failed task, so it is neither. An
email that the mail service refused, or that is uncertain, is shown in its own
place. So are a confirmation, a leader email and a test: they alert nobody
here. Only the current campaign's mail in the current mode counts, in Testing
as in Production. During a restore review nothing is judged, so an open
incident stays as it is.

**Cost.** One query a minute, under the work order that operational intake
holds. It reads the current campaign's waiting emails by their (campaign,
state) index, the open occurrences of its current sends by theirs, and one row
per sending of a report. For each it reads the newest run of its task by index.
Only a failed one is looked at further, and the first that counts ends the
query.

### Families lost in a refresh

A full refresh is refused only when a count fell by more than 25 percent
([full cycle](#full-cycle)). A smaller loss goes through: a real clean-up in
ParishSoft can look the same, and a refusal would hold back every other
change. But Families that are gone by mistake get no email and cannot sign in,
and nobody would notice. So the Administrators are told
([#4052](https://github.com/epiphany40223/parishkit/issues/4052)), as
`families_lost`, "A ParishSoft refresh left fewer Families in the campaign".

- **What is counted.** The portal-eligible Families: those that the campaign's
  [Families rule](../data/spec.md#campaign-families) selects. They can sign in,
  and those with an address are mailed. Every full refresh records the count
  already. A Family that only lost its email address still counts: it can sign
  in, and [Data to fix](../admin-portal/spec.md) lists it.
- **When it is told.** More than 5 percent and at least 10 Families fewer than
  the largest count of the last 7 days and of the refresh just before them.
  That is the refusal's own comparison, so small losses add up: 4 percent a
  night is told on the second night.
- **What is not compared**, as for the refusal: counts under another Families
  rule or of another organization, and counts from before a loss that a person
  accepted, by [Accept this change
  once](../admin-portal/spec.md#accept-a-large-parishsoft-change-once) or a
  raised limit. A first refresh has nothing to compare with. A refused refresh
  changed nothing. Without a campaign, or once it is closed, nothing is told: no
  Family is mailed or signs in then, and the office makes Families inactive.
- **One alert for one loss.** It is a WARNING, by email and in Slack if that is
  used. It never repeats or escalates, and later refreshes that find the same
  count say nothing. A further loss beyond both limits, counted from the refresh
  the incident opened with, ends it silently and opens another.
- **How it ends.** By itself and silently, at the first check that finds no such
  loss any more: when most of the Families are back, or a week after the refresh
  that lost them. Back means that at most half of each limit is still missing, so
  a count that moves about the limit sends one alert, not many. System logs reads "Ended". No button says "this is right": the
  line asks for nothing then, and goes away.
- **Where it shows.** System health's
  [ParishSoft tile](../admin-portal/spec.md#health-problem-registry) and [Refresh
  from ParishSoft](../admin-portal/spec.md#manual-parishsoft-refresh) show the two
  counts and the time while the incident is open. Home counts it among the system
  problems. The alert has no counts, since its text is fixed, and links the tile.
- **What it asks for.** To look in ParishSoft, put back the Families missing by
  mistake, and then choose Refresh now: the next scheduled refresh can be a day
  away, and the invitation due before it.

**It costs the refresh nothing.** The operational collector (once a minute)
judges it afterwards, from the counts in the promoted manifests
(`source/families_lost.py`), so it can neither slow nor fail a refresh. A fault
in the check is one ERROR entry a minute, in a savepoint, and holds back no
other alert. During a restore review nothing is judged, so an open incident
stays as it is.

The state and notice triggers know the kind (frozen migration
`0288_families_lost.sql`), and the notice table admits a WARNING for it.

### The server's clock was set back

The Administrators are told
([#4141](https://github.com/epiphany40223/parishkit/issues/4141)), as
`clock_set_back`, "The server clock was set back". Either of two things happened,
and the site cannot tell which:

- **The clock was ahead, and is right now.** The site
  [goes on](../data/spec.md#campaign-daily-report-facts), but Administrators may
  have to sign in again, and work and email queued before the step wait until the
  clock has caught up.
- **The clock was right, and is behind now.** The same holds, and Google also
  refuses every sign-in to the Admin portal and can refuse all email, until the
  time is corrected
  ([#4066](https://github.com/epiphany40223/parishkit/issues/4066)).

The Family form works in both. So the words ask first for a look at the server's
time, and then say what holds in each case.

- **How it is noticed.** The operational collector (once a minute,
  `jobs/clock_health.py`) compares the database's clock with the time at which the
  newest finished task ended. The collector itself ends a task every minute, so
  that time is seldom more than a minute old. It is stored, so a reboot, which is
  when a wrong clock often shows, loses nothing. All times are UTC, so summer
  time changes nothing.
- **When it is told.** When the clock is more than 5 minutes behind that time.
  Time synchronization corrects a clock by seconds, and after a shorter step the
  work goes on before anybody has read an alert. The measure can be up to two
  minutes short, so a step just over the limit may not be told.
- **One alert for one step.** It is CRITICAL when it opens, by email and in Slack
  if that is used, and isn't observed again while it is open, so it never repeats.
  A further step before the clock has caught up sends no other alert; System
  health then shows the new time. The amount it shows can then be too small,
  since it is measured from when the first step was seen.
- **It doesn't wait for the clock itself.** An incident that was open before the
  step [stands still](#how-an-incident-ends), so this one has a kind of its own.
  And intake has one task for each clock minute, but after a step back the minutes
  come again, each with its task already done: no alert of any kind would start
  until the clock had caught up. So while tasks have ended at a later time, their
  number is part of the minute's key, and intake goes on every minute, but for up
  to two minutes just after a further step and just before the clock has caught up.
- **How it ends.** At the first check after the clock has caught up, with the
  resolved notification.
- **Where it shows.** System health's
  [Version and services tile](../admin-portal/spec.md#health-problem-registry)
  says by about how much the clock went back and when the work starts again. The
  alert has neither, since its text is fixed, and links the tile. The worker's
  process log has one WARNING, `server_clock_set_back`, with the seconds.
- **What it asks for.** That the server operator checks the server's date and time
  now, and corrects them if they are wrong, best with time synchronization. That
  can't wait for the end of a send, since Google may be refusing it. After a step of
  more than a day, not just to wait but to ask for help: queued email would go out
  far too late.

Not seen: a clock that ran ahead and wasn't put back, and a clock set back while no
finished task was stored yet, on a new site. While the time is wrong, Google can
refuse the alert's own email too; Slack and the Admin pages still have it.

Tasks that follow the clock by themselves are [#4141](https://github.com/epiphany40223/parishkit/issues/4141)'s second step, not built yet.

### The server's updates

Built in [#3553](https://github.com/epiphany40223/parishkit/issues/3553),
[#3590](https://github.com/epiphany40223/parishkit/issues/3590),
[#3628](https://github.com/epiphany40223/parishkit/issues/3628) and
[#3641](https://github.com/epiphany40223/parishkit/issues/3641). What the
Administrator decided is marked *Decided*; the rest is the design as built,
which no separate decision covers. The host-tooling spec marks those of the
updater *Proposed*.

A server that [updates itself](../../host-tooling/spec.md) at night can fail
with nobody watching. Home says so
([home page](../admin-portal/spec.md#home-page)), but only to an Administrator
who opens it. So operational intake, in the general worker, reads the
updater's status file
([HT-R-031](../../host-tooling/spec.md#logging-and-status)) once a minute and
keeps two incidents of its own, which need no log entry
(`jobs/update_health.py`). While no source scope is admitted, as during a
restore review, a new trouble may wait until that ends, since nothing else
need wake intake:

- **`update_failed`**, "The server could not update Stewardship":
  - A release marked as failed (HT-R-032), or a site held for a person,
    alerts at once.
  - A release that ran and that a person went back from alerts nobody
    ([#3835](https://github.com/epiphany40223/parishkit/issues/3835)):
    its mark says so (HT-R-033), and Home and System health do too. An
    open alert, such as of the checks refused before the rollback was
    recorded, ends once it is. When the person went back from an update
    that did not finish, the failure was real: it stays one, told once and
    open until that release or a newer one runs, as when the updater itself
    rolls back, since the server still cannot install that release.
  - A check that was refused, abandoned or interrupted, or that failed
    without a mark, alerts only when a later day's check could not install
    either: one at least 20 hours after the first was seen, since a daily
    check can come some hours early within its window (P-6). One that the
    next day's check makes good so writes to nobody, at night or later.
    The updater's timer fires every 15 minutes, and a run that its policy
    lets check nothing keeps the last check as it was, with its time
    ([HT-R-031](../../host-tooling/spec.md#logging-and-status),
    [#3574](https://github.com/epiphany40223/parishkit/issues/3574)), so
    the quiet hours between two nights neither end such a trouble nor count
    as a later check; nor does a run put off because the site was busy. The
    alert is repeated only once a later check, at least 20 hours after the
    last notice, could not install either, so with a weekly cadence not each
    day of a week in which the server does not look again.
  - An update cut short whose services the timer cannot start again is
    refused at each firing
    ([HT-R-046](../../host-tooling/spec.md#host-state-and-locks)), so it
    alerts 20 hours after the first, if the general worker runs. When it is
    among what stays stopped, only the updater's own notice, sent from the
    host at the first refusal, can tell anyone. This alert does not count
    that notice, so a trouble that lasts is told again a day later.
  - An update only put off ("deferred") raises nothing, unless it is stuck.
    *Decided (2026-12-21,
    [#3622](https://github.com/epiphany40223/parishkit/issues/3622), the
    Administrator's answers 2 and 3):* an update put off three nights in a
    row because the site was busy alerts, as does a busy check that still
    cannot tell a day later; no other work is held back to force the update
    in. As built (#3628), the updater counts both in its status file
    (HT-R-031's
    [A stuck update](../../host-tooling/spec.md#logging-and-status)): the
    nights put off, each counted once its window has ended, and since when
    the busy check has given no answer. The alert comes once the third
    night's window has ended, or once a check at least 20 hours after the
    first still has no answer (the next update time's), and then once a day
    while it lasts, whatever the cadence: unlike a refusal's, the file says
    it still holds, so with a weekly cadence it is repeated each day of the
    week too. It is this incident, with its fixed words, since the site
    still runs and Home names which. Beside a failed release, which is told
    once, it is told once at least 20 hours have passed since the last
    notice, by the worker's clock: a busy deferral after a failure keeps
    the failed check, and its time, as it was.
  - It ends when the file shows no such trouble: the release or a newer one
    runs, the hold is over, a check could install again, or (for a stuck
    update) an update went in, a night found nothing to install, the busy
    check answered, or the server's policy held updates on purpose
    (checking or installing off, or the campaign hold, HT-R-031's
    **A stuck update**).
- **`update_checks_stopped`**, "The server may have stopped looking for
  updates": the last successful check is three days old, the age at which
  Home says so too, or the file could not be used for a day. The age (#3641)
  follows the updater's policy, as its status file gives it (HT-R-031's
  [How often it checks](../../host-tooling/spec.md#logging-and-status)): ten
  days when it checks weekly, and none while checks are turned off, which
  ends an open alert; a change of policy can start the count again, as that
  point says. The alert's
  fixed words, "three days or more", are true of ten. It is the only
  sign of a timer that no longer runs. The days count from the
  status file's last successful check
  ([HT-R-031](../../host-tooling/spec.md#logging-and-status),
  [#3574](https://github.com/epiphany40223/parishkit/issues/3574)), since
  the last check may be a refusal, a new one at every firing of the
  timer, or an old one kept; while no check has succeeded, from when the
  file was first written; and from the last check when the file has neither
  field (an older updater) or its first-written time cannot be used. A successful
  check more than ten minutes ahead of the server's clock makes the file
  one that cannot be used, as the last check does. It ends at the next
  successful check. If the site itself was down for more than six hours,
  its worker must first have seen the old check for a day, so that coming
  back alerts nobody before the updater has had its turn.

**Update runs in System logs** (*Proposed*,
[#3214](https://github.com/epiphany40223/parishkit/issues/3214);
`jobs/update_runs.py`). The same intake records what the file says the updater
did, as an audit event with the system as actor
([data](../data/spec.md#job-outbox-and-audit-records)), so that an office
can see later what happened in a night: the versions, the step an update stopped
at, and when. The updater cannot: it has no database login, and the site is
down while it works.

| Event | Recorded when |
|---|---|
| `server_update_installed` | an update went in, and this site runs its version |
| `server_update_rolled_back` | an update failed, and the updater put the version before it back |
| `server_update_unsettled` | one did not finish, and the site is held for a person (not "held", which on the Updates page is the campaign's hold) |
| `server_update_failed` | one did not finish, and the file says neither |
| `server_update_stopped` | a check was refused, abandoned, interrupted or failed, and the version stayed |
| `server_update_went_back` | a person went back from a version (HT-R-033) |

- **What stays out:** a check that found nothing to install and an update put
  off, which would only fill the log; and the reason of a refusal, which the
  file has only as the updater's own text. The update log on the server has both.
- **Once.** The event's subject is made from the run's own time and version, and
  intake holds the work order, so two processes, a restart or a retry record it
  once. It stays the one record when the file tells the same update otherwise
  later, as once a person has settled it. A restored database has lost the
  record, so the run still in the file is recorded again.
- **No flood.** The updater tries a refused update again every 15 minutes, each
  time with a new time, so a refusal is recorded as `server_update_stopped` only
  20 hours or more after the last such record, counted to the refusal's own
  time: the file keeps a night's last one until the next night. The refusals of
  a held site are not recorded while its `server_update_unsettled` is the newest
  of these records and no check has worked since. A held site refuses before it
  looks for a release, so a check that worked shows that the hold ended, and
  the next one is recorded. Whatever a file or a wrong clock says, at most ten
  are recorded in 24 hours; the tenth leaves a WARNING `update_runs_limited` in the worker's process log,
  and a run that is still in the file after that time is recorded then. One with
  a time more than ten minutes ahead waits until that time, and a record made
  while the clock ran ahead counts for none of these limits.
- **Limits, accepted.** The file holds only the latest update, check and mark,
  so of two runs while the site is down the earlier is lost. An update whose
  updater was killed before it wrote the file has no record of its own; if it
  left the site held, the next refusal is recorded as `server_update_unsettled`,
  without versions. That a person mended a failed update on the server is not
  recorded. After ten records in 24 hours, a run that leaves the file before the
  time is over is lost. These records do not wake intake, so on a site that has
  no ParishSoft source yet, one still being set up, a run is recorded late, or
  lost to the next one. `server_update_went_back` names as the version gone back
  to the one that runs when it is recorded, which is a later one if another
  update went in first.
- **These records alert nobody.** The two incidents above do, by rules of
  their own.

Three answers of the file decide nothing more. With no file, automatic
updates are not set up: neither incident opens, and an open one ends. A
newer updater's form leaves both as they are, since this release understands
nothing in it. A file that cannot be used ends no `update_failed`, as it is no
evidence that the failure is over.

While an alert lasts and somebody can act on it, as on a site held for a
person, it is repeated at most once a day, whatever the operational policy's
minutes: they are for faults that cannot wait. A release marked as failed is
told once, since only a newer release settles it (HT-R-032), but a check
refused beside it on a later day is told as a repeat, since somebody can act on
that. Another release that fails, or a site then left held, is a repeat too, so
it waits until a day after the last notice. The wait before a first alert is a
silent WARNING episode, which System logs shows only when it ends.

Each incident is a check of its own, so an error in one leaves the other. If
the server's clock ran ahead and was put right, an incident last seen at a time
still to come stays as it is until then, as the database requires; the other
goes on.

The words are fixed, as every alert's are, and say what happened, whether the
site still works and whom to ask. They name no release, step or time from the
file, and no server: Home shows those that can be checked.

When an update leaves the site held for a person, or cut short with
something that the timer cannot start again, the server tells Administrators
itself at once, also while the site is down, with the one-off command of the
updater's [`notify` hook](../../host-tooling/spec.md#stewardship). It says
how the update ended, why, the versions and whether the site runs. *Decided
(2026-12-20, #3590):* the server sends nothing of an update refused, put off or
abandoned with the site as it was, since the portal tells of those that last;
and a notice that runs inside the running `mail-dispatch` goes by email, not
to Slack. One failure still sends one alert.
`update_failed` looks for the notice of the run that left the trouble, the
first since that run wrote its failure into the status file:

- **Told:** it counts as this incident's last notice. A failed release is not
  told again, and a site held for a person is only told again a day later.
- **Being told:** the incident waits, five minutes at most.
- **Not told, or perhaps not:** the incident alerts as it does without one.

The notice is not this incident's own, since the command may not open one. So
when the trouble is over, a RESOLVED message goes only if the portal alerted
too.

In four rare cases the same failure is told twice, or the portal waits a day.
Each is accepted:

- A message that had no certain answer may have arrived, and the portal tells
  it too.
- The worker still runs after the failure and looks in the few seconds between
  the status file and the notice's row: the portal and the server both tell.
- A backup from before the update is restored, which takes the row with it,
  while the status file still names the failure: the portal tells it again.
- An update is killed outright (a power cut), so it writes no failure of its
  own. The next one, which finds the site held, tells of it. If it cannot, the
  portal goes by the last failure in the file. Where the server told that one,
  the portal stays silent until a day after it.

### Late work during a bulk Family send

The scheduler's due-work check (`SCHEDULER_LAG`) calls a task late when it is
admitted more than 90 seconds after it was due, and CRITICAL `due_work_lag`
follows once lateness has lasted the operational escalation window (15
minutes by default). A [bulk Family send](#bulk-family-send) enqueues every
delivery task at the send's due time, and the mail consumers take tens of
minutes to work through them (about 30 minutes for 1,000 messages), so most
of those tasks start long after 90 seconds by design. Judged that way, every
normal send raised the alarm (#634). Every preparation task of an invitation
falls due at once too, and preparing them can take as long as sending (#4492).

So while a send is in progress, its waiting preparation and delivery tasks
are judged by the send's own progress instead. "In progress" is the
deployment-wide test the
[bulk-send hold](#daytime-refreshes-wait-for-a-bulk-family-send) uses, not a
per-send count: at least 10 pieces of Family send work remain across all
sends, counting due messages pending, waiting to retry or being submitted and
Family preparation tasks queued, running or waiting to retry, where a retry
or a sending limit's deferral counts only once it is near and an email that
only a person sends again does not count. Each send whose tasks are waiting
is then judged on its own, its preparations apart from its deliveries, since
the worker does the one and the mail sender the other: if either stands
still, the other's progress must not hide it. Each of the two is late only
when either:

- **it has stalled:** for the deliveries, no email of the send settled (sent,
  failed or uncertain) for more than 10 minutes; for the preparations, none
  was prepared for as long. The 10 minutes never begin before the longest
  waiting task of that kind fell due: for a preparation when preparing was
  due, for a delivery when its email was prepared, or at the send's due time
  if it was prepared ahead. They are twice the Send progress panel's
  five-minute "stalled" window, so a brief provider back-off does not by
  itself start the alarm; with the escalation window, CRITICAL follows 25
  minutes without progress;
- **it has overrun:** its longest waiting task fell due more than 2 hours
  ago, however steadily the send progresses. This is the same 2 hours a send
  may hold daytime refreshes back for; a launch-size send takes 30 to 75
  minutes.

A confirmation waits its turn beside the send. So while a send is in
progress, a waiting confirmation is late after 10 minutes instead of 90
seconds (#4492): with 1,000 Families answering during a send of 1,057 emails,
the longest wait was 385 seconds. If only confirmations stand still during a
send, CRITICAL follows after about 25 minutes; a mail sender that is away
shows through the send's own deliveries.

Every other task type, tasks whose worker lease expired, other delivery tasks
(report emails, tests and alerts), and a send's last few emails and the
confirmations beside them, once fewer than 10 pieces remain, keep the
90-second rule. While Production delivery is paused only messages count
towards "in progress", as for the bulk-send hold.

A late check records why, in the CRITICAL entry's closed `due_work` context
(counts, seconds and identifiers only):

- for the 90-second rule, and a confirmation's 10 minutes: the task type of
  the worst (most late) task, how many tasks were late and that worst lateness
  against the task's own limit;
- for a send: its schedule definition and revision ids, the type of the late
  tasks (preparation or delivery), how many of its emails remain (with those
  not prepared yet, but without those that only a person prepares or sends
  again) and how many are done, how long that kind of work has gone without
  progress, how long since its longest waiting task fell due, and the limit
  it broke. Durations, not times, so System logs shows no raw timestamp. When
  other tasks also broke their own limit in the same check, the send's
  context is kept and their number is added as `other_late_count`.

The scheduler passes the context to the checkpoint trigger in a
transaction-local setting; a context the allowlist refuses is dropped rather
than blocking the CRITICAL entry. If the check cannot read which tasks
are Family send work or confirmations, or a send's progress, it logs a WARNING
and treats only the tasks it could not judge as unknown (neither late nor
healthy); other delivery tasks keep their own limit, and the scan moves on.

### What went wrong, and recovery

Every operational log entry at WARNING, ERROR or CRITICAL records enough
structured context for [System logs](../admin-portal/spec.md#logs) to say
exactly what went wrong (#633). A table of required context keys per event
([`audit.log_contract`](../../../../src/parishkit/stewardship/audit/log_contract.py))
is checked where entries are written, an event without a row there counting
as missing every key. A failure record must never become a failure itself,
so only the test settings refuse an incomplete entry; in production it is
written with what it has and a WARNING `log_contract_incomplete` process-log
line records the miss. Contract tests check every Python call site and every
SQL trigger that writes such an entry, and that every serious process-log
line carries a category, task, limit or count, not only its event name.

The context stays within the closed operational schemas (counts, durations in
seconds, closed words and identifiers; never names, addresses, provider text
or exception messages), mirrored by `stewardship_safe_context_v1`:

- `failure`: what failed as a closed word (a ParishSoft read's category, such
  as `provider_status` with its HTTP status or `provider_timeout`; a health
  check the operational intake runs; an Administrator alert, security notice
  or Slack alert that could not be sent; the mail provider as a whole), the
  failure's category where an exception caused it, the task, message and
  attempt involved, a closed provider answer (`smtp_transient` and the like),
  and what happens next: `retry` after `retry_seconds`, as attempt `attempt`
  of `attempt_limit`, or `failed` (given up); for a shifted ParishSoft
  read only, the check that found it (`shift`) and the collection it was
  reading (`collection`), and for a dangling reference only, both
  together, the record it names (`record_kind`, `record`), as
  [Full cycle](#full-cycle) lists them
  ([#2911](https://github.com/epiphany40223/parishkit/issues/2911), frozen migration 0222);
- `due_work`: late scheduled work, as described
  [above](#late-work-during-a-bulk-family-send), and a late campaign start or
  close with its occurrence and task, its lateness and the limit; and
- `recovery`, below.

**Recovery is logged.** When an operational incident resolves, the database
writes one INFO `incident_recovered` entry naming the incident, its kind, how
long it lasted and how many times it was observed. It shares the correlation
of the CRITICAL entry that opened the incident, and names that entry, so
the related-entries icon on either lists the two together. An incident opened without a
log entry (backup and sign-in health) keeps its own correlation. An episode
whose end still needs follow-up (a backup encryption key change, which ends
when the change is no longer recent, or when an Administrator confirms the
newest backup opens with the kept private key, rather than when anything
checked the key), or that nothing proved over ([a quiet end, or a stopped
go-live](#how-an-incident-ends)), reads "Ended", with the instruction a
resolved notice of its
kind would carry (`operational_content.RESOLVED_INSTRUCTIONS`), never
"Recovered"; a key change itself sends no resolved notice (#2637). The kinds that a
healthy check ends (`RECOVERED_KINDS`) read "Recovered", followed by such words
if they have any. Automation-session notices get no entry: they end after an hour
without events, which is not a recovery, and the dashboard's automation
notices already say what happened. The
[critical-problems banner](../admin-portal/spec.md#navigation-and-home)
then says the problem ended.

A `due_work_lag` entry is never empty: when the scheduler's scan cannot name
what was late, or its context is missing or refused, the entry still records
the 90-second per-task limit. System logs says "This entry was recorded
without detail." for a WARNING-or-above entry with neither a sentence nor any
field, such as one written before #633.

Frozen migration 0008 (after #622's 0007) widens the allowlist, gives the SQL
producers that logged an empty context their detail, adds the event and the
recovery trigger, and refuses to commit unless all of it is installed.
Entries written before it keep their original context; System logs lists
their fields without a sentence.

## Shutdown and upgrade behavior

Workers stop claiming new jobs, finish or checkpoint within their termination
grace, and release/expire leases. The worker container's two processes, and
the mail-dispatch container's two, drain together within the one grace period.
Only one scheduler runs: a second one, such as a replacement started during a
rollout before the old one stopped, cannot take the scheduler's session lock
and exits at once without scheduling anything, and Compose restarts it until
the lock is free. Database occurrence keys are unique in any case. Database
migrations run before new web/worker versions receive traffic; mixed-version
compatibility requirements are declared per migration.
