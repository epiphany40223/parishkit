# Stewardship Admin automation interface

This specification defines a programmatic interface to the Admin portal
([#463](https://github.com/epiphany40223/parishkit/issues/463)). An operator,
script or AI assistant on the deployment host can start any action and read
any state the Admin portal offers, without clicking through pages, under the
same authorization checks, database guards, previews and audit trail as the
page, acting as a named Administrator who approved it once in the browser. The
Admin pages themselves stay defined by the
[administration portal specification](../admin-portal/spec.md), and the role
model by the [overview](../spec.md#actors-and-authorization); this document
states only how the same actions are reached without a browser.

Since the Administrator's decision of December 6, 2026
([#2777](https://github.com/epiphany40223/parishkit/issues/2777)), the
command line reaches every page through one generic interface, `pages`,
`get`, `post` and `help`, that runs the Admin portal's own views in
process, as the ParishKit-wide
[admin automation spec](../../automation/spec.md) requires of every
product. That spec owns the general rules (no per-page twins, the page
document, progressive disclosure, `--yes`, the exit codes); this document
is Stewardship's session adapter: its sessions, threat model,
authorization and audit, and how the general rules apply here.

Implementation is the [ADM-11 work package](../../../plans/stewardship/admin-portal.md#adm-11-admin-automation-interface).

## Administrator decisions

The Administrator decided these on October 4, 2026 (recorded on #463); what
changed from the first proposal, and why, is in [decisions](#decisions).
Items 12 to 15 came later that day, on the Administrator's reasoning that the
command line runs only on the deployment host, so anyone able to use it has
already wholly compromised the system, and it should be as useful as possible
to the real Administrator. Items 16 to 19, also on October 4, settled the
last open questions. Items 20 to 22 came on December 6, 2026 (recorded on
[#2777](https://github.com/epiphany40223/parishkit/issues/2777)) and
replace the per-page commands with the generic interface; no decision
remains open.

1. **Interface:** host command line only; HTTP API rejected; MCP deferred to
   its own issue.
2. **Identity:** the command line acts as a named Administrator through a
   session that Administrator approves once in a signed-in browser; no service
   account and no installed standing token.
3. **Scopes:** read-only and full.
4. **Who may pair:** Administrators only.
5. **Fresh-gated and irreversible actions** (the
   [fresh-gated actions](#fresh-gated-actions-from-the-command-line), such as
   the final Production confirmation and pre-start withdrawal, and the
   irreversible Testing cleanup): no per-action browser approval (and, since
   [#1547](https://github.com/epiphany40223/parishkit/issues/1547), no page
   needs a recent sign-in either). A full-scope session may run them; the command line asks for
   confirmation at the prompt, which `--yes` skips (since decision 20,
   there is no prompt: a confirmation is given by `--yes` together with
   the typed value or acknowledgement field the page asks for). Every
   action is audited under the approving Administrator.
6. **Emergency pause:** no per-action browser approval either, as in 5.
7. **Secret replacement:** browser-only for now (reversed by decision 15).
8. **Family-level personal data:** only in owner-only export files from a
   full-scope session; terminal output shows counts and summaries only.
9. **Session lifetime:** independent of the approving browser session; up to
   30 days, chosen at pairing (default and maximum 30); revocable at any time
   from the portal; ends immediately when the approving Administrator loses
   the Administrator role or is removed. Read-only and full sessions follow the
   same rules.
10. **Order:** live-campaign commands first, go-live and withdrawal last.
11. **Session file:** an owner-only (0600) file on the host, passed in to the
    container, so sessions survive deploys and container restarts.
12. **No rate limits:** no per-session limits and no limit on unknown-secret
    lookups. Applying the same rationale, review also dropped the attempt
    limit on the approval page's user code.
13. **High-impact changes:** a full-scope session may make the
    [high-impact changes](#high-impact-changes) (granting Administrator, and
    deleting or demoting another Administrator; domain sign-in rules and
    disabling an identity no longer exist since #952), with the same authorization and audit
    as the portal.
14. **Notices and audit are kept:** they inform; they do not restrict.
15. **Secret replacement is allowed** from the command line (reverses 7): the
    secret is read from a file or standard input on the host, never from an
    argument, never echoed or logged, with the same validation,
    confirmation and audit as the portal (see
    [secret replacement](#secret-replacement)).

16. **Approval-page scope and lifetime:** pre-filled from the request,
    lowerable, never raisable (see [pairing](#pairing)).
17. **Notification channels:** a dashboard notice for every event; email and
    Slack, through the operational alert routes, for approval, refused use,
    user, role and rule changes, key and notification changes, and the three
    irreversible actions (see [notifications](#notifications)).
18. **Host binding:** a session is bound to an application-specific digest of
    the host's machine identity, so a host rebuild that changes it ends every
    session, and the wrapper exits 2 when `/etc/machine-id` is missing (see
    [session file](#session-file)).
19. **Role grants need no fresh sign-in** (#383): the portal keeps its
    low-friction role changes, and sessions follow the portal. Since #1547 no
    Admin action needs a recent sign-in.

20. **One generic interface, no new twins** (December 6, 2026): every Admin
    page and action is reached through `pages`, `get`, `post` and `help`,
    which run the real views in process under the automation session
    ([generic interface](#generic-interface)). No new per-page command
    ("twin") is written. Typed confirmations and irreversibility
    acknowledgements are ordinary form fields that the command refuses
    without `--yes`. The automation sessions, scopes, notices, audit and
    the `AdminCaller` seam stay.
21. **Existing twins are deprecated and removed now** (December 6, 2026):
    every `pk-stewardship admin` area and verb other than the generic and
    session commands is deprecated today and removed, with its read models,
    catalog, parity ledger and tests, by
    [#2779](https://github.com/epiphany40223/parishkit/issues/2779) (the
    ledger) and [#2780](https://github.com/epiphany40223/parishkit/issues/2780)
    (the twins), scheduled now rather than after the second parish's
    campaign, to cut CI time and code to maintain.
22. **ParishKit-wide** (December 6, 2026): the rule holds for every
    product, Sync included, through the top-level
    [admin automation spec](../../automation/spec.md); the dispatcher,
    extractor and discovery are shared code with a session adapter per
    product, and this specification's sessions are the first adapter.

## Purpose and scope

On launch day (October 3, 2026) the operator and an AI assistant on the host
repeatedly had to ask the human Administrator to click through pages: starting
full ParishSoft refreshes, moving the Initial invitation schedule, the go-live
readiness, cleanup, link preparation and confirmation steps, a Family test
email, and reading progress pages. The assistant could observe only through
read-only SQL, and had to guess state from tables and re-check UI labels in
templates.

This interface gives them:

- **parity:** every Admin action and read reachable through one host command,
  `pk-stewardship admin`, whose `get` and `post` run the page's own view;
- **identity:** every command runs as the named Administrator who approved its
  session, with that Administrator's current roles;
- **unattended operation:** once approved, a session runs any action its
  scope allows, including the fresh-gated ones, without the Administrator at a
  browser, for at most 30 days;
- **safeguards:** previews, version checks and the database guards wherever
  the page has them, `--yes` for privileged (fresh-gated) and irreversible
  actions, and notices to every Administrator when a session is approved and
  when it takes such an action;
- **readable state:** a versioned JSON page document for every page, and a
  generated list of pages, so automation neither scrapes HTML nor queries
  tables.

It is not a speed-up. A command runs the same per-message code under the same
locks as the page; the throughput work is
[#476](https://github.com/epiphany40223/parishkit/issues/476) (seeding) and
[#447](https://github.com/epiphany40223/parishkit/issues/447) (bulk send).

## Decision summary

- A **host command line** runs inside the web container with
  `docker compose exec -T web pk-stewardship admin …`, through a host wrapper
  that feeds it the session file. There is no HTTP JSON API and no MCP server
  in this work (see [interface choice](#interface-choice)).
- Commands act through an **automation session**: a durable database record,
  approved by one Administrator in a signed-in browser, that lives up
  to 30 days. Its secret stays in an owner-only file on the host; the database
  keeps only its SHA-256 digest (see [automation sessions](#automation-sessions)).
- Each invocation opens a short-lived **command session**, an ordinary Admin
  session row linked to the automation session, so every existing session-bound
  check and SQL guard sees a live Admin session.
- Commands use the **web's restricted SQL login** and a narrow, web-equivalent
  Django assembly with the web's signing keyring, so every SQL guard and grant
  applies as for the page.
- **Fresh-gated (privileged) actions accept a full-scope automation session**,
  including integration key and backup key replacement; only the one-time
  setup wizard and the pages listed under [excluded pages](#excluded-pages)
  stay browser-only. No action checks a sign-in's age
  ([#1547](https://github.com/epiphany40223/parishkit/issues/1547)), so the
  session does not stand in for anything: each SQL guard binds the row to a
  live session of the actor, which a command session is (see
  [SQL guards that accept automation sessions](#sql-guards-that-accept-automation-sessions)).
- **One generic interface** (decision 20): `pages` lists the Admin pages,
  `get` and `post` run a page's real view in process under the command
  session and print its [page document](#output-documents), and `help`
  prints the verbs' usage and the help topics. A preview's response offers
  its confirm form with the same signed token as the page, which `post
  --from … --form` submits; a typed value or acknowledgement is an ordinary
  field that needs `--yes`.
  The per-page commands were deprecated (decision 21) and
  [#2780](https://github.com/epiphany40223/parishkit/issues/2780) removed
  them.
- **Automation notices** reach every Administrator's dashboard through a new
  notice store; the most important also open new fixed-text operational
  incident kinds, which the existing alert routes send by email and Slack (see
  [notifications](#notifications)).
- Views and the dispatcher share **one caller seam**, `AdminCaller`, so the
  view's own admission sees the automation channel (see
  [caller seam](#caller-seam)).
- **Schema change:** four new tables and four new functions (besides their
  guard triggers); the incident-kind constraint and three operational and
  task-type functions extended; and six amended guards, in two forward
  migrations under the
  [post-launch schema policy](../operations/spec.md#post-launch-schema-policy)
  (see [schema impact](#schema-impact)).

## Threat model

The command runs inside the web container. Anyone who can run
`docker compose exec web` (root or the host's Docker group) already holds the
web's SQL login, Valkey ACL and mounted credentials, and could open a Django
shell. This interface does **not** defend the deployment against a host
operator with that access and hides no data from that operator. That is the
Administrator's premise for this interface: the command line can be used only
on the deployment host, so anyone able to use it already controls the whole
system and gains little from it. It is therefore built to be as useful as
possible to the real Administrator, with notices and audit that inform rather
than limits that restrict.

What it does guarantee:

- **Integrity for well-meant automation.** A command reaches the database only
  through the same service functions, locks and SQL guards as the page, so an
  operator or assistant cannot skip validation by accident, and a direct SQL
  write is never the easier path.
- **Attribution.** Every change is attributed to the named Administrator who
  approved the session, and every state-changing command is in the audit trail,
  marked as coming from that automation session, next to the domain records it
  produced.
- **A live Administrator sign-in behind each session.** The database refuses
  to create a session unless the approving browser session is a live Google
  sign-in of an Administrator (of any age, since #1547). That the
  Administrator actually clicked **Approve** rests on the page's
  CSRF-protected form, as for every other Admin action.
- **No new network exposure.** Nothing new listens on the public origin except
  the approval and access pages, which are ordinary authenticated Admin pages.
- **A useless database copy.** The database stores only a digest of each
  session secret, so a database dump or backup cannot be turned into a session.

### What a stolen session file allows

The session file is the only secret a session needs. It is usable only by a
process inside this deployment's web container (or a restored copy of it),
because only that process holds the web's SQL login on the backend network. A
copy taken elsewhere is useless by itself. In practice "stolen" therefore
means one of:

- an AI assistant or script on the host that was given the file and does more
  than intended, for example after a prompt injection;
- another host account that can read the file and also run Docker;
- a host backup, snapshot or disk image restored elsewhere together with the
  database.

Until it expires (at most 30 days) or is revoked, a full-scope session in such
hands can do, without the Administrator present, everything that Administrator
can do in the portal except the first-Admin setup wizard:

- confirm Production, which starts email to every Family, and withdraw before
  start;
- run Testing cleanup, which deletes Testing data that cannot be restored;
- pause, resume or resolve Family email delivery, and close the Family portal;
- send test email to chosen Families;
- change schedules, campaign content and configuration, which changes what
  Families receive and when;
- change users: grant Administrator to another address, add users, or demote
  or delete the **other Administrators** who would receive the
  notices; grants outlive revocation of the session;
- change or remove the Slack settings that carry the notices;
- replace integration keys (ParishSoft, Google Workspace, mail, Slack) and the
  backup encryption key, which could cut off refreshes, mail, alerts or the
  ability to read future backups;
- write Family-level personal data into export files on the host;
- acknowledge notices and security events on the approving Administrator's
  own dashboard (each other Administrator still sees them until they
  acknowledge).

So the detective controls below can be weakened by the session they watch:
a session that first removes the other Administrators and Slack leaves only
the approving Administrator's own dashboard and email. The Administrator
accepted this (decision 13): someone holding the file on the host could make
the same changes through a Django shell, without any notice at all.

Host access already exposes the installed credentials themselves, so replacing
them adds little an intruder lacked (decision 15). It cannot run the setup
wizard, act as anyone but its Administrator, extend its own
lifetime, approve a new session (approval needs a Google sign-in in the
browser), revoke automation sessions or acknowledge automation notices
(see [excluded pages](#excluded-pages)), or print credentials. What a
read-only session can do is defined once, under [scopes](#scopes).

### Mitigations

- **Administrators only, approved in the browser.** Only an Administrator can
  approve a session, and only from a live, Google-signed-in browser session;
  the SQL guard on the session table enforces both.
- **Bounded lifetime.** At most 30 days, requested at pairing; the approver can
  shorten it, never lengthen it. The command line warns on standard error when
  a session has less than 72 hours left.
- **Narrow scope by choice.** A read-only session cannot change anything. The
  scope is requested at pairing and the approver can lower it, never raise it;
  the operator guide recommends read-only sessions for assistants that only
  watch, and the shortest lifetime that fits the task.
- **Revocation and listing.** The [Automation access](#revocation-and-listing)
  page lists every live session of any Administrator first and, on request,
  the Administrator's own ended sessions, with label, scope, deadline, last
  use and host, liveness computed at read time, and any Administrator may
  revoke any live one; revocation takes effect at the next command, in Python
  and in SQL.
- **Ends on role loss, removal, recovery and restore.** Every command, and every
  guard that accepts automation, re-checks that the Administrator is still a
  live, enabled portal user with the Administrator role and that no offline
  Admin-access recovery has happened since approval; the restore procedure
  revokes every session with an operator command (see
  [session rules](#session-rules)).
- **Secret kept out of reach.** A 256-bit secret, made on the host, kept in an
  owner-only file outside every container, passed on standard input, never
  printed or logged, and stored in the database only as a digest.
- **Host binding.** Each session records an application-specific digest of the
  host's machine identity; use with a different digest is refused and revokes
  the session (see [session file](#session-file) for its limits).
- **Audit and notices.** Every `post` has its own audit event.
  Approval, **every** fresh-gated or irreversible action, every change a
  session makes to user rules or notification settings, and every refused use
  create a dashboard notice for every Administrator; the most important also
  go out by email and, when configured, Slack, as the
  [notifications](#notifications) table states. Slack is optional, so no
  notice depends on it.
- **`--yes` by intent.** A form that confirms a fresh-gated or irreversible
  action, or asks for a typed value or acknowledgement, is submitted only
  with `--yes` and, where the page asks for one, the typed value itself
  (see [command-line confirmation](#command-line-confirmation)).

### Accepted trade-off

The first design required a human Google sign-in, and for irreversible steps a
browser approval of the exact action, every time. The Administrator chose on
October 4, 2026 to drop that, because the command line exists for agents and
larger-scale automation that must run without a person approving each action.
The consequence, accepted knowingly, is that whoever holds a full-scope session
file on the host can take irreversible, Family-visible actions in the
Administrator's name for up to 30 days, and the controls above are mostly
**detective** (audit, listing, notices, revocation) rather than **preventive**.
A host operator could always force such actions through a Django shell, but
that was a deliberate, visible bypass; this interface makes it the supported
path, with attribution. Since such a holder already controls the host, limits
on the command line would hinder the Administrator more than an intruder, so
there are none (decision 12). The remedies are to give assistants read-only
sessions unless they must act, to choose short lifetimes, to keep a second
Administrator who receives the notices, and to revoke a session as soon as its
task is done.

## Interface choice

### Host command line

`pk-stewardship admin pages|get|post|help [options]`, with the session
commands, run in the web service with `docker compose exec -T web`, is the
only interface this specification requires (decision 21 deprecated the
per-page `pk-stewardship admin <area> <verb>` commands, and #2780 removed
them). It needs no new listener, reuses the operator's existing host access
and the in-container command pattern of `health`, `load-check`,
`source-form-check` and `engagement-backfill`, and keeps the
[architecture's public-interface rule](../architecture/spec.md#public-interfaces)
(no public REST or GraphQL API) intact. An AI assistant uses it over the same
SSH session it already uses for read-only diagnostics.

The host wrapper, `tools/stewardship-ops/pk-admin`, joins the operator scripts
of [#459](https://github.com/epiphany40223/parishkit/issues/459). It is a POSIX
shell script because the host has Docker but not the ParishKit Python package.
It supplies the Compose project and file arguments and the web configuration
path, makes the session secret at pairing, chooses and reads the session file,
sends the [preamble](#session-file), decides whether to forward standard
input, reads the host files a `post` uploads and the secrets it passes
(see [uploads and downloads](#uploads-and-downloads) and
[secret replacement](#secret-replacement)), refuses to write a streamed
file to a terminal, and writes `--out` files on the host
([personal data on the command line](#personal-data-on-the-command-line)).
It holds no other behavior: every rule stays in the package. The
[operator guide](../../../guides/stewardship-admin-automation.md) also shows
the same steps by hand. The wrapper has its own tests in CI, run against a
fake `docker` on `PATH`, covering file creation and modes, session selection,
the preamble and input forwarding, the terminal refusal for a streamed
file, and the `--out` file checks.

The wrapper starts, stops and waits for its processes as the
[process-safety spec](../../process-safety/spec.md) asks, with the two
departures below. It refuses to start (exit 2, before
anything runs) when HUP, INT, QUIT, TERM or CHLD was ignored at its start,
as under `nohup` or as a non-interactive script's background job, since a
shell can neither trap nor reset such a signal: on Linux it reads them from
`SigIgn` in `/proc/$$/status`, under bash elsewhere from `trap -p`, and any
other shell is refused with advice to run it with bash
([#2671](https://github.com/epiphany40223/parishkit/issues/2671)). `exports
clean` starts no job and is exempt. (`export fetch`'s own download, which
the shell started with INT and QUIT ignored, was marked to accept those two
until #2780 retired `export fetch`.)

- **No job control (departs from PS-R-003 and PS-R-004).** The run and
  the job that sends the watch's stop stay in the
  wrapper's process group, with INT and QUIT ignored as a POSIX shell
  without job control starts every background job, rather than in groups of
  their own under `set -m`. On the hosts `/bin/sh` is dash, whose `set -m`
  needs a terminal (without one it turns job control off with a warning)
  and, at a terminal, moves the shell into a new process group in the
  terminal's foreground, so the input writer already reading the terminal
  for a key or an answer is stopped by SIGTTIN and the run hangs. Instead
  the wrapper traps HUP, INT, QUIT and TERM and stops each of its jobs
  itself: it finds the job's processes by walking its tree from the job's
  `$!` with pgrep, sends TERM, waits up to 5 seconds, sends KILL to what is
  left (saying so on standard error and in its log, PS-R-014) and waits for
  the job (PS-R-011, PS-R-013, PS-R-015). Each process is stopped (STOP),
  and its children are listed only once `ps` shows it stopped, so that a
  fork already under way has completed; it is continued (CONT) after its
  own signal (TERM, or KILL in the walk after the grace). A child it
  starts meanwhile is therefore listed and stopped with it, such as the key
  reader the input writer starts just after the key prompt, which would
  read the terminal after the wrapper exits
  ([#3340](https://github.com/epiphany40223/parishkit/issues/3340)). A
  `ps` or pgrep that a second Ctrl-C ended is run again (up to ten times in
  all), so a listing is not cut short; after ten, no children are taken
  from it. Every command of the walk and the stop tolerates failure, a
  pause that a second Ctrl-C ended included, so the wrapper's `set -e`
  cannot end it partway. Some risks remain. A process that
  has not stopped within about a tenth of a second (one in an
  uninterruptible wait) is listed anyway, and a thread of a threaded
  program other than its main one may still finish a fork late; either
  could leave a child running. If the wrapper itself ends during a walk
  without finishing it (KILL or the out-of-memory killer, which no trap
  can catch, or a failed fork), the processes the walk has frozen stay
  stopped, not running, until something continues or kills them; a walk
  takes a `ps` and a pgrep per process, so that window is short. Once the
  walk has frozen the job, a job list that cannot be had counts as the job
  still running, so the job is continued, or killed, never left frozen. A
  job still running a tenth of a second after its TERM is walked and sent
  TERM once more: one stopped just as it started may still have had the
  wrapper's own TERM handler and lost the first. The watch's docker client
  and the stop command still run in sessions of their own where
  `setsid -w` works ([watching progress](#watching-progress)).
- **No time limit of its own on the run (departs from PS-R-012).** The
  wrapper puts no limit on its `docker compose exec`, the run or `export
  fetch`'s download. The command in the container bounds its own waits
  ([correlation and logging](#correlation-and-logging): the pairing,
  `--watch` at most three hours, lock and statement timeouts); and a `-`
  input is read until the caller ends it. No one limit
  fits every command (a watch, a large streamed export), and `docker exec`
  forwards no signal, so a limit that ended the client would not stop the
  command in the container, only abandon it with a write's outcome unknown.
  A hung client (a stalled Docker daemon) is ended by the operator, or the
  calling automation's own limit, with Ctrl-C, TERM or HUP, which the
  wrapper handles as above.

Both departures are exceptions the Administrator approved on 2026-12-05
([#2671](https://github.com/epiphany40223/parishkit/issues/2671)).

### HTTP JSON API (rejected for now)

A token-authenticated `/admin/api/` would allow remote tools, but it widens the
attack surface of the public origin, needs CSRF-free bearer authentication,
rate limits and scoping that the browser session does not, and contradicts the
architecture's rule against a public API. If a remote need appears, a later
specification can expose the same service layer over HTTP.

### MCP and tool wrappers (deferred)

An MCP server or tool wrapper can follow later as a thin adapter that runs
`pk-admin` over SSH and passes its JSON through. It must not hold its own
credentials or add actions. It is tracked as its own issue.

## Automation sessions

An automation session is a durable record that lets the command line act as
one Administrator until it expires or ends. It is a delegation from a
Google-authenticated Admin session, not a new way to sign in; the Google-only
rule in
[identity and session security](../architecture/spec.md#identity-and-session-security)
stands. In LOCAL, where the
[local test sign-in](../local-environment/spec.md#local-test-sign-in) stands
in for Google sign-in or sits beside it, the approval page accepts that
sign-in exactly as other Admin pages do.

### Session records

Two new tables hold the sessions (see [schema impact](#schema-impact) for why
a table is now required):

- **`stewardship_automation_session`**, one row per approved session:
  - `id` (UUID), `created_at` (the approval instant), `updated_at`, `version`,
    `actor_id` and `correlation_id`, as for other mutable records; on an
    ending update `actor_id` is the Administrator who revoked it, or null when
    the system ended it;
  - `principal_id`: the approving Administrator, as whom every command acts;
  - `approving_session_id`: the browser `PortalSession` that approved it (an
    opaque UUID, kept after that row is cleaned up);
  - `authenticated_at`: that browser session's Google sign-in instant, kept as
    audit evidence (any age since #1547);
  - `expires_at`: at most 30 days after approval;
  - `scope`: `read_only` or `full`;
  - `label`: 1 to 64 printable characters describing the session (for example
    `launch-ops assistant`); the operator guide says to put no personal data
    in it, and pages, email and Slack escape it as text;
  - `secret_digest`: the lowercase hexadecimal SHA-256 of the session secret,
    unique;
  - `host_digest`: the [host digest](#session-file) given at pairing;
  - `last_used_at`: the start of the latest admitted command;
  - `revoked_at` and `end_reason`, both set together, once.
- **`stewardship_automation_login`**, one row per command session:
  `portal_session_id` (primary key; an opaque UUID with no foreign key),
  `automation_session_id` (a foreign key to the session table) and
  `created_at`. Rows cannot be updated. `cleanup_admin_sessions`, run by the
  [maintenance task](#maintenance-task), deletes the link rows whose command
  session no longer exists after it deletes Admin session rows, and the guard
  admits a delete only in that case. Attribution
  after that rests on the [command events](#audit-attribution).

A session is **live** while `revoked_at` is null, `expires_at` is in the
future, its principal is an enabled portal user whose current user role is
Administrator (the projection of `stewardship_export_authorized_v1(principal,
true)`), and no offline Admin-access recovery (`stewardship_admin_revocation`)
was recorded after its approval. Listings and guards compute liveness at read
time, so a session whose Administrator lost the role shows as ended at once;
the next command or the [maintenance task](#maintenance-task) then records the
reason on the row.
Session rows are never deleted; like audit events, they are kept for
attribution.

`end_reason` is one of `logout` (the command line's `logout`),
`revoked_by_owner`, `revoked_by_administrator` (another Administrator on Portal
users), `role_lost`, `user_removed`, `recovery`, `restore`,
`revoked_by_operator` (the operator's revoke-all command), `host_mismatch`,
`misused` or `pairing_abandoned`. Expiry needs no reason: a row past
`expires_at` is ended.

### Pairing

Pairing has two steps, so an agent gets the code at once and can relay it:

1. **Start.** The operator runs
   `pk-admin login start --name <name> --label <text> --expect-email <address> --scope read-only|full [--days N]`.
   `--name` names the
   session file and is 1 to 32 characters from `a-z`, `0-9` and `-`; the
   label is free text shown on the pages. `--expect-email` and `--scope` are
   required; `--days` is 1 to 30 and defaults to 30. The wrapper creates the
   session file (see [session file](#session-file)) with a fresh 256-bit
   secret and runs `pk-stewardship admin login start` with the same options
   and the preamble.
2. The command computes the secret's digest and stores a pairing record in
   the Valkey namespace the web ACL already grants, with a ten-minute expiry:
   the secret and host digests, name, label, expected email, requested scope
   and days, under `stewardship:auth:v1:automation-pairing:<user code>`
   (written with `SET NX`; a collision draws a new code), plus a key from the
   secret digest to the user code. The user code is eight unambiguous letters
   and digits. The secret itself never leaves the command's memory. It prints
   at once, flushed, one document with `final` false and `result` holding
   `user_code`, `approve_url` (`<origin>/admin/users/automation/approval/`,
   built from the route by name, never written out) and
   `expires_at`, and exits 0.
3. The Administrator opens the link in a browser signed in to the portal. The
   page requires the Administrator role and a live Admin session; it checks no
   sign-in age ([identity and session security](../architecture/spec.md#identity-and-session-security),
   [#1547](https://github.com/epiphany40223/parishkit/issues/1547)). It
   then asks for the user code. Code entry has no attempt limit (applying
   decision 12's rationale): only a signed-in Administrator reaches the field, a wrong code identifies no pairing record, and
   because `--expect-email` is required, a correct guess can only approve a
   pairing that expects the guesser's own email. The code's ten-minute life
   and 40 bits of entropy suffice, and no Valkey failure can block approval.
   The page refuses when the signed-in email differs from the expected email,
   and that refusal shows no label, scope or other detail of the pairing.
4. The page shows the label, the expected email, the requested scope as plain
   text, the first 12 characters of the requesting host's digest, and the
   requested lifetime and scope, both pre-filled and lowerable but not
   raisable. Against a confused deputy it says to approve only a code the
   Administrator started in their own terminal, or that someone they trust
   started for them just now. It gives a plain warning that a full-scope
   session can run every Admin action the
   approver can, including Production confirmation, withdrawal and Testing
   cleanup, without asking again, until it expires or is revoked. A
   CSRF-protected **Approve** button submits it. The page follows the Admin
   confirmation guidance of
   [#523](https://github.com/epiphany40223/parishkit/issues/523) (G27): one
   plain sentence of explanation, the result shown in place, and a way back to
   where the Administrator came from.
5. Approval, in one transaction, re-checks the approver's current
   authorization and inserts the session row with the approving session's
   UUID and `authenticated_at`, records `automation_session_approved` and
   creates the approval [notice](#notifications). The SQL guard refuses the
   insert unless the approving session is live, belongs to the principal, is
   not a command session, and the principal is an Administrator; the
   sign-in's age is not checked. The pairing record is left as it is: `wait` recognizes
   the approval by the new session row's secret digest.
6. **Wait.** `pk-admin login wait --name <name> [--timeout SECONDS]` (default
   and maximum ten minutes, bounded by the pairing record's expiry) runs
   `pk-stewardship admin login wait` with the preamble. It finds the pairing
   record through the secret digest and checks it every two seconds. On
   approval it consumes the record atomically (one Lua `EVAL` deletes both
   keys, and only while the digest still names this code), refuses and
   revokes the session (`misused`) if its principal's email differs from the
   record's expected address, records the use (`last_used_at`), and prints
   the session document (UUID, name, label, principal email, scope,
   deadline), never the secret. A later `wait` with the same secret, after a
   successful one, prints the document again. On timeout it logs
   what it waited for, the limit and the elapsed time, and exits 5 with
   `pairing_pending` while the record lives, so `wait` can run again; once the
   record has expired it revokes a session created with its digest and never
   collected (`pairing_abandoned`), exits 5 with `pairing_expired`, and the
   wrapper deletes the file.

The approving browser session is not changed, and nothing it does later
(sign-out, timeout, a new sign-in) ends the automation session.

### Session file

The session file lives on the host, never in a container:

- **Location.** `<root>/run/admin-automation/<name>.session`, where `<root>`
  is `PARISHKIT_ROOT` or `/opt/parishkit`, as for every other default path
  ([runtime storage](../operations/spec.md#runtime-storage)); `--session-dir`
  in the wrapper overrides the directory. The wrapper runs as root, not as the
  application user (10001). Provisioning makes `<root>` the application user's
  with mode 0700, so no other login reaches the directory, or the Compose file
  that the wrapper names. That mode stays: `retarget-image` refuses any other
  on `<root>`, an access list's included, which it asks only once an update has
  stopped the site. The operator creates
  `<root>/run/admin-automation` once, owned by root with mode 0700; each
  session file is mode 0600 and owned by the login that runs the wrapper,
  which refuses any other owner. Deploys, image retargets and container
  restarts do not touch the directory, so sessions survive them.
- **Why not `credentials/`.** The backup mounts the whole `credentials` tree
  read-only into the backup container and archives it (`ARCHIVED_TREES` in
  `backup.py`), and the restore runbook changes that tree's owner to the
  application user, which would make the wrapper refuse the files. The
  `run/admin-automation` directory is in no archived tree, under no
  `run/persistent` store, and mounted into no container. Nothing cleans `run/`
  today; any future cleanup of it must skip this directory. A test checks the
  rendered Compose files and the backup's archived trees for it. A session is
  never restored from a backup; it is paired again.
- **Selecting a session.** `--session <name>`, else the `PK_ADMIN_SESSION`
  environment variable, else the only file in the directory. With several
  files and no choice, the wrapper exits 2 and lists the names.
- **Creation.** The wrapper creates the file with `umask 077` and exclusive
  create (it never overwrites), writing 32 random bytes from the operating
  system as unpadded base64url. It refuses a directory or file with wider
  modes or another owner.
- **Format.** One line, at most 128 bytes:
  `pk-admin-session/1 <secret>`, where `<secret>` is 43 base64url characters.
  Nothing else (no UUID, email or deadline) is stored, so the file reveals
  nothing but the secret.
- **Passing it in.** The file is mounted into no container: mounting it into
  the web service would expose every session to the long-running web process.
  Instead the wrapper sends a **preamble line** on standard input,
  `pk-admin-session/1 <secret> <host digest>`, and every command requires
  `--session-stdin`, which reads exactly that line first. The wrapper then
  forwards its own standard input only when the command line contains a `-`
  input (for the generic verbs, a `FIELD=-` value; no command prompts, see
  [command-line confirmation](#command-line-confirmation)); otherwise it
  closes input after the preamble, so an interactive run never waits on a
  terminal nobody is typing into. A secret given with `--secret`, and a
  file given with `FIELD=@PATH`,
  travel each as one tagged base64 line right after the preamble (see
  [secret replacement](#secret-replacement) and
  [uploads and downloads](#uploads-and-downloads)). For the generic verbs
  the order is fixed (`parishkit.automation.frames`): the saved page
  document of `--from FILE` (`pk-admin-document/1`, at most 8 MiB), then the
  `--secret` value, then each upload in command-line order, then any
  forwarded `FIELD=-` value. The command line the container sees names
  each of them `-` (`--from -`, `--secret FIELD=-`, `FIELD=@-`), never a
  host path; a line that is missing, mistagged, not base64 or more than one
  byte over its limit is a usage error that names no part of it.
- **Host digest.** HMAC-SHA256 keyed with the host's `/etc/machine-id` over the
  fixed text `parishkit-admin-automation/1`, in lowercase hexadecimal, as
  `machine-id(5)` recommends for application-specific identifiers; the raw
  machine identity never leaves the host. The wrapper computes it on each run;
  it is never stored in the file. Without a readable `/etc/machine-id` the
  wrapper exits 2.
- **Host binding.** The command compares the preamble's host digest with the
  session's `host_digest`. A mismatch refuses the command, revokes the session
  (`host_mismatch`) and creates a [notice](#notifications). This catches a file
  used with the stock wrapper on a different machine. It does not catch a
  disk image, snapshot or cloned virtual machine that keeps `/etc/machine-id`
  (the restore procedure covers a restored database by revoking every
  session), nor
  anyone with Docker access, who can send any digest. A host rebuild that
  changes the machine identity ends every session, which must then be paired
  again.
- **Ending.** `pk-admin logout` runs `pk-stewardship admin logout` and then
  deletes the file. A revoked or expired session's file is useless, and the
  wrapper deletes it when the command reports `session_ended`.

An operator may hold several sessions, each in its own file.

### Command sessions

Each invocation, after the preamble, admits itself in one short transaction:

1. It finds the session row by `secret_digest`. No row means exit 5 with
   `session_missing` and a process log entry for every one; the first unknown
   secret from a
   host digest in an hour also creates a dashboard notice and observes
   `automation_refused` (this groups the notices; it never delays or refuses
   a command).
2. It locks the row and checks that the session is [live](#session-records)
   and the host digest matches. A session that is no longer live because of
   role loss, removal or recovery is revoked with that reason; the command
   exits 5 with `session_ended`.
3. It creates a new Django session and `PortalSession` for the principal
   through a dedicated function (not `issue_admin`, which ends the request's
   own session; it shares only the row-creation core) with
   `authenticated_at` equal to the automation session's `authenticated_at`,
   `last_activity_at` = now, and `expires_at` the earlier of now plus four
   hours (the [watch limit](#watching-progress) plus a margin) and the
   automation session's deadline. Its Django session data carries the
   automation marker, the automation session UUID, the scope, the current
   recovery epoch and the current authority fingerprint, besides the view
   state an earlier invocation kept
   ([Django session reuse](#django-session-reuse)). It inserts the
   `stewardship_automation_login` row and sets `last_used_at`.

The command session's key never leaves the process. Ordinary admission
(`authenticated_admin`) then runs on it as for a page, so every existing
session-bound check, and every SQL guard that requires a live Admin session
with recent activity, applies unchanged. A long `--watch` records activity on
its command session at most once a minute, as a heartbeat, so the 60-minute
idle checks hold while the process lives. At exit the command sets the command
session's `revoked_at` directly, without an audit event (the automation
session's events carry the attribution); a crashed process leaves a row that
idles out and is cleaned up as usual. Where a page ties staged work to the
sign-in that made it (Parish logos' staged uploads), the command line's
sign-in is the automation session, not one command session, so a later
command of the same automation session can finish it (#1865).

If the principal's roles or Ministries change while a command runs, ordinary
admission on the web would rotate the session. For a command session it
instead ends that command session and refuses the command with exit 5,
without rotating or calling `rotate_token`. The next command re-evaluates the
principal; the automation session itself ends only if the principal is no
longer an Administrator.

### Session rules

- **Lifetime.** A session lives until `expires_at` (at most 30 days after
  approval) or until it ends. Use does not extend it, nothing renews it, and
  there is no idle limit on the automation session itself. Every command
  whose session has less than 72 hours left writes a warning to standard
  error.
- **Role loss, removal, recovery and restore.** A session ends as soon as its
  principal is no longer an Administrator, is disabled or removed, or an
  offline Admin-access recovery is recorded. Every command checks this before
  acting, and every
  [guard that accepts automation](#sql-guards-that-accept-automation-sessions)
  checks it again in SQL, so no command succeeds after the change even before
  the row is marked revoked.
- **Restore.** A restored database holds the restored sessions' digests, and
  the session files survive on the host. The v1 restore is the
  [manual restore procedure](../../../plans/stewardship/v1-launch.md#manual-restore-for-v1-replaces-item-2)
  (the automated [restore](../operations/spec.md#restore) of OPS-06 is
  deferred), so it and the backup runbook's real
  restore have a step, after the database is restored and before `web` starts:
  `pk-stewardship revoke-automation-sessions --reason restore`. It is an
  offline operator command in the `admin-recovery` profile, on the existing
  `pk_stewardship_admin_recovery` login (which already revokes Admin sessions
  for `recover-admin`, through column grants only since #389: `SELECT` on `id`,
  `principal_id`, `revoked_at`, `expires_at`, `last_activity_at` and `version`,
  and `UPDATE` on `revoked_at`, `version`, `actor_id` and `correlation_id` of
  `stewardship_portal_session`); that login's offline grants also hold
  `SELECT` and column-level `UPDATE` (`revoked_at`, `end_reason`, `version`,
  `updated_at`, `actor_id`, `correlation_id`) on
  `stewardship_automation_session`, and `INSERT` on the notice table;
  `offline_grants` and `admit_offline_database` declare and verify them. Like
  `recover-admin`, it runs with every online service stopped (the offline
  startup lease). It revokes every unrevoked, unexpired session with `restore`,
  writing their audit events and notices with plain `INSERT`s, and prints only
  a count. The operator may also run it with `--reason revoked_by_operator` to
  end every session at once. When OPS-06 lands, its fenced initialization step
  does the same. The Restore review is therefore worked only in a browser:
  every session has ended, and none can be approved until the release.
- **No rate limits.** Commands are not limited per session or per host
  (decision 12); only the `--watch` minimum interval and the page's own
  limits (for example a preview token's lifetime) apply. The approval page's
  user-code entry has no attempt limit either (see [pairing](#pairing)).
- `pk-stewardship admin whoami` prints the session document (UUID, label,
  principal email, current roles, scope, deadline, last use).
- `pk-stewardship admin logout` revokes the session (`logout`) and prints
  `{"ended": true, "end_reason": "logout"}`. If another ending committed
  between admission and logout, nothing changes and it prints
  `{"ended": false, "reason": "already_ended", "end_reason": ...}` with
  that ending's reason; both exit 0, and the wrapper deletes the file.
- The sessions themselves are listed by `get automation_access` (the
  [Automation access](#revocation-and-listing) page, with its `ended`,
  `live_sort` and `ended_sort` parameters). #2780 removed its deprecated
  twin, `pk-stewardship admin sessions`.

### Maintenance task

The `automation_maintenance` task type is executed by the general worker
(`pk_stewardship_worker`) and produced
by its own scheduler producer at most once an hour (other producers, such as
`produce_collection`, run more often and only when they have work). The task
type is registered wherever task types are listed: the worker's compiled
registry (`runtime_background.py`), `jobs/queue_wait.py`, the task labels in
`jobs/views.py` and `stewardship_task_type_login_v1`. Each run:

- runs `cleanup_admin_sessions` in its bounded batches, which deletes ended
  Admin session rows (browser and command sessions) and their Django sessions,
  then deletes link rows whose command session no longer exists;
- runs `cleanup_family_sessions` and then `cleanup_anonymous_sessions`, each
  in the same bounded batches (500 rows, at most 20 batches a run; the next
  run takes the rest)
  ([#2362](https://github.com/epiphany40223/parishkit/issues/2362)). The
  first deletes ended Family sessions (signed out, revoked, idle 60 minutes
  or past their four-hour deadline) through
  `stewardship_family_session_purge_v1`, which also cancels each one's open
  forms, releases those forms' source pins and deletes its Django session;
  a Testing session that a sealed go-live cleanup inventory owns is left to
  that cleanup. A session that ended less than 15 minutes ago in a closed
  campaign is left to the next run, so that a form still open at the close
  [can learn why](../parishioner-portal/spec.md#form-state-and-navigation) it
  was refused
  ([#3732](https://github.com/epiphany40223/parishkit/issues/3732)); it is
  revoked, so it admits nothing. A session that simply lapsed is deleted
  without a `family_session_ended` audit event, which would be dated at cleanup
  rather than when it ended. The second deletes expired Django sessions
  that no Admin or Family session names (an unfinished Google sign-in, a
  visit that never signed in, an automation session's lapsed
  [view state](#django-session-reuse)) through
  `stewardship_anonymous_session_purge_v1`, and expired one-use OAuth state
  receipts;
- marks sessions that are no longer live but not yet revoked (`role_lost`,
  `user_removed`, `recovery`), recording `automation_session_ended` and a
  notice for each;
- resolves the open automation incidents that have been quiet for an hour
  (see [notifications](#notifications));
- deletes the
  [service status records](../admin-portal/spec.md#service-status-records)
  of processes that have not reported for a day (ADM-13);
- deletes the refresh slot decision records due more than eight days ago
  ([#632](https://github.com/epiphany40223/parishkit/issues/632); see the
  operations specification's
  [temporary retention and housekeeping](../operations/spec.md#temporary-retention-and-housekeeping));
- deletes the example Families kept for a refused large ParishSoft change
  once it is superseded, promoted over, accepted or a week old;
- deletes the `heartbeat` and `progress` task events of task runs that
  finished (succeeded, failed or cancelled) more than 30 days ago, through
  `stewardship_task_event_prune_v1`
  ([#386](https://github.com/epiphany40223/parishkit/issues/386)). Each
  batch takes up to 20 such runs that finished in the week past the cutoff,
  found through the partial index `task_terminal_updated`, in its own short
  transaction with a 5-second statement and 1-second lock limit, never under
  the work-order lock: it touches only finished runs' liveness rows, which
  no writer changes. A batch stopped by a limit is a WARNING
  `task_timed_out` entry (what, limit, elapsed) and ends the pass; the pass
  also ends at a 60-second budget (an INFO `retention_budget` entry) or when
  nothing is left, and the next hourly pass resumes. Every task run and its
  other events (claims, transitions, expiry and recovery) are kept, and the
  append-only guard refuses every other deletion. The 30 days are a code
  constant (`EVENT_RETENTION_DAYS`); changing them is a code change, and
  the function refuses fewer than 7. Runs older than the week's window are
  not revisited, so after an outage longer than that an operator catches up
  by hand, as the runtime guide's
  [task event retention](../../../guides/stewardship-runtime.md#task-event-retention)
  step says. A setup source load's progress
  page reads its progress events, so after 30 days a finished load shows
  no counts.

After the session steps, the endings and the incidents, one INFO entry logs
each of their counts (counts only, no identifiers).

The worker's grants, through the database grant manifest, are what
`cleanup_admin_sessions` and the liveness check use: column-level
`SELECT` on the session columns the cleanup reads (never
`session_id`, a credential the worker must not read), column-level `UPDATE`
(`revoked_at` with a version bump) and `DELETE` on `stewardship_portal_session`;
`EXECUTE` on `stewardship_admin_session_purge_v1`, which deletes the ended
rows' Django sessions for it; `INSERT` on `stewardship_audit_event` for the
`admin_timeout` and `automation_session_ended` events; `SELECT` on the tables
`stewardship_export_authorized_v1` (executable by everyone) and the recovery
check read; `SELECT` and `DELETE` on `stewardship_automation_login`;
`SELECT` and the same column-level `UPDATE` as above on
`stewardship_automation_session`; `INSERT` on the notice table; and what
resolving its incidents needs on `stewardship_ops_incident`. The session guard
admits the worker's ending update only with the three reasons above. For the
Family and anonymous cleanups (#2362) the worker reads, on
`stewardship_family_session`, only `id`, `family_id`, `mode`, `expires_at`,
`last_activity_at`, `revoked_at` and `version` (never `session_id`) and locks
rows through the column-level `UPDATE` the campaign boundary already grants;
it executes `stewardship_family_session_purge_v1` and
`stewardship_anonymous_session_purge_v1`, which do every deletion that
touches a session key and return only counts, so it holds no grant on
`django_session`, the forms or their pins; and it has `SELECT` on
`fingerprint` and `expires_at` and `DELETE` on
`stewardship_oauth_consumption`.

### Scopes

The approving Administrator confirms or lowers the requested scope, stored on
the row:

- **read-only:** `get` of every page the Administrator may open except
  those that show Family-level personal data
  ([personal data on the command line](#personal-data-on-the-command-line)),
  and `pages` and `help`; no `post` (except forms the adapter names as
  passive reads, such as filters that travel in a POST body), no
  download, and so nothing that changes state, sends mail, queues work or
  creates or downloads an export;
- **full:** every page and action the Administrator's roles allow,
  including the fresh-gated ones.

This is the one definition of the scopes; other sections link here. A
scope never adds a capability. Read-only is enforced twice: the dispatcher
refuses a read-only session's `post` and download before sending anything
(`denied`, exit 1), and the seam refuses again where the action is taken:
for an automation caller with read-only scope,
`authenticated_admin(activity=True)`, `admit_admin_action` and
`sign_in_instant` all refuse.

### Revocation and listing

The source of truth is `stewardship_automation_session`.

- **Automation access** (`/admin/users/automation/`), a new entry in the
  Users and access menu group (the portal has no separate account menu),
  offered to Administrators only, opens on every live session of any
  Administrator, the first table on the page, with the Administrator's
  address, label, scope, approval time, deadline, last use and a short form
  of the host digest. Its "Include ended sessions" checkbox (#621) adds that
  Administrator's sessions that ended in the last 30 days, with when and how
  each ended and never a Revoke control. The page's only parameters are
  `ended=yes` (the checkbox, unticked by default), `live_sort` and
  `ended_sort` (each table's sort, from that table's fixed tokens, newest
  approval first by default); any other parameter, value or token is
  refused. Host, status and action columns do not sort. The checkbox and the
  headings refresh the page in place, each keeping the others' choices (see
  the portal's
  [in-place controls](../ui-conventions/spec.md#in-place-controls)).
  The live table is an action table
  ([row actions and confirmation](../ui-conventions/spec.md#row-actions-and-confirmation);
  [#879](https://github.com/epiphany40223/parishkit/issues/879)): each live
  session has a Revoke icon button in its Actions column,
  which asks in the confirmation dialog first. Confirming sends a
  CSRF-protected POST of that one `session_id` to the collection,
  `/admin/users/automation/sessions/` (`revoked_by_owner` for one's own,
  `revoked_by_administrator` otherwise), whose query carries the page's
  state; both tables then redraw in place from the page's own address. A
  request naming no session, several, or a malformed one is refused, and a
  session that has already ended is left as it is. There is no bulk revoke.
  The list stays off the Users page, which lists only who may sign in
  (#952). Approving a new session from this page works as the approval
  page does.
- From the command line, `get automation_access` reads the page. Revoking
  and acknowledging stay browser-only, as before
  ([excluded pages](#excluded-pages)); `logout` ends the command line's own
  session.

Revocation sets `revoked_at` and `end_reason`, records
`automation_session_ended` with the revoking Administrator as actor, and takes
effect at the next command or guard.

### Refusals in both directions

- **Web.** `authenticated_admin` is the enforcement point. Every Admin view
  reaches it, and so do the `AUTH_ROUTES` session views
  (`/admin/session/status`, `/admin/session/renew`) that authenticate
  themselves; `/admin/logout` checks the marker before `end_admin`. On the web
  path a session whose data carries the automation marker is refused, signed
  out and its automation session revoked (`misused`), with a security warning
  and a notice. A command session's key never leaves the command process, so
  such use means tampering inside the container.
- **Command line.** `AdminCaller.from_automation` accepts only a session
  secret; it never accepts a browser session key, so a copied browser cookie
  cannot drive it.
- **Approval.** Refused for a non-Administrator, from a command session (the
  SQL guard checks `stewardship_automation_login`), from a browser session
  that is no longer live, and for a mismatched expected email.

### Notifications

Notices are detective controls, in two layers.

**Dashboard notices** carry the detail. The existing security event record
(`stewardship_policy_security_event`) is tied to a configuration activation
and a role rule and cannot carry them, so the
[first migration](#schema-impact) adds:

- **`stewardship_automation_notice`**: one insert-only row per notice, with its
  kind (`approved`, `fresh_gated`, `irreversible`, `policy_change`,
  `refused`, `ended`), the automation session, the command
  type where there is one, the campaign where there is one, the correlation
  ID and the time;
- **`stewardship_automation_notice_ack`**: one row per Administrator and
  notice they have acknowledged.

The Admin dashboard shows every unacknowledged notice, with the session label
escaped as text, to every current Administrator until that Administrator
acknowledges it; acknowledging affects only one's own view. Since
[#1673](https://github.com/epiphany40223/parishkit/issues/1673) the list,
with its Acknowledge and Acknowledge all controls, is on the Automation
access page, where the sessions it names can be revoked; Home, the Admin
dashboard, shows each Administrator only the count, "N automation notices to
acknowledge", linking that list
([Home page](../admin-portal/spec.md#home-page)). The alert texts below name
Automation access, which the alert's link opens
([#4195](https://github.com/epiphany40223/parishkit/issues/4195)).

**Email and Slack** use the existing operational alert path rather than a new
mail purpose. That path is bound in SQL to operational incidents: the outbox
guard, the operational cohort and recipient bindings, the prepare and
dispatch checks, and `stewardship_ops_content_v2`, which renders fixed text
from a closed list of incident kinds and has no place for a label. It sends
to the Administrators of the active configuration and, when configured, to
Slack. So four new incident kinds are added, each with fixed text naming no
session, label or Family, which tells Administrators to review the
automation notices on Automation access:

- `automation_approved`: "An automation session was approved";
- `automation_irreversible`: "An automation session took an irreversible
  action";
- `automation_policy_change`: "An automation session changed user access,
  integration keys or notification settings";
- `automation_refused`: "An automation session was refused".

They open at CRITICAL so the routes send them at once. As for every incident,
one episode per kind is open at a time: a burst of events opens one episode,
later events in it count as occurrences with the routes' usual repeat notices,
and the [maintenance task](#maintenance-task) resolves an episode after an hour
without events, so the next event sends a new message. Resolving sends the
routes' `resolved` notice, as for every incident that was sent; it is kept,
because it tells Administrators the burst is over and where the detail is.
`stewardship_ops_content_v2` therefore has resolved-phase text
for the four kinds: "No further automation events of this kind in the last
hour. Review the automation notices on Automation access if you have not
already." The command line
observes these incidents as the web login, so the incident guard admits the
web for these kinds. Delivery happens after commit and never blocks or undoes
the action.

A new mail purpose with its own content function, recipient binding and
dispatch checks would let messages carry the label and reach a just-removed
Administrator, but would duplicate about seven SQL functions of the
operational path; it is not proposed. Because the routes reach only current
Administrators, a session that removes the other Administrators first leaves
them unnotified; the Administrator accepted that (decision 13).

| Event | Dashboard notice | Email and Slack (operational routes) |
| --- | --- | --- |
| Session approved | Yes | `automation_approved` |
| Production confirmation, withdrawal or Testing cleanup through a session | Yes | `automation_irreversible` |
| Any other [fresh-gated action](#fresh-gated-actions-from-the-command-line) through a session, except the changes in the next row (such as pause, resume, resolution, chosen-Family test, Family portal maintenance, Stop this send, Update ParishSoft, a Family-code, mail-merge or financial export) | Yes | No |
| A session changes user rules, replaces an integration key or the backup key, or changes Slack or other notification settings | Yes | `automation_policy_change`, observed when the session submits the change, before the configuration installer applies it; dispatch re-checks Administrator status, so an Administrator the change removes is not reached |
| Refused use (an unknown secret, first per host digest per hour; host mismatch; web misuse) | Yes | `automation_refused` |
| Session ended by revocation, role loss, recovery or restore | Yes | No |

Every event also appears in the [system logs](../admin-portal/spec.md#logs).
Nothing carries the secret, digests or Family data.

The notices and incidents are recorded where the action is taken, in the
action's own transaction, so a `post` to the page records them exactly as
the per-page commands did. Go live's Start go-live (Testing cleanup),
Confirm Production and Cancel go-live (the pre-start withdrawal) record the
`irreversible` notice and observe `automation_irreversible`. Users' and
Portal users' high-impact changes, Integration settings' Slack changes and
removals, Finish switching to the new key, a key replacement and the backup
key change record the `policy_change` notice and observe
`automation_policy_change`. The page's path records them for an automation
caller whatever the channel that sends it (#2779): `confirm_intent`'s
`policy_change` (the Users page and a row's Delete, for a change that
grants, demotes or deletes an Administrator, read from the recorded
request's base and patch; an integration settings page's Apply, for
Slack; Finish switching; the backup key change) and `save_credential`,
for every key replacement, each call `sessions.record_policy_change` in
the change's own transaction, once per invocation. No option of the
command line can leave it out, and a web caller records nothing.

### High-impact changes

A full-scope session may make the changes the portal treats as high impact,
with the same authorization, configuration request, security event and audit
as the portal (decision 13):

- granting Administrator to an address (which also raises the portal's own
  [security event and email](../admin-portal/spec.md#user-change-checks-and-alerts));
- demoting or deleting another Administrator.

Each also creates an `automation_policy_change` notice, as does any key
replacement and any change to Slack or other notification settings. These
changes keep the portal's low-friction role maintenance (decision 19, #383).

## Running a command

### Process admission and database login

`pk-stewardship admin` admits itself as `engagement-backfill` does: the
admitted web profile (`admit_online_service` returns the web role), the
lifecycle mounts, a non-offline `StartupLease`, and `admit_runtime_database`
on the **web's own restricted SQL login**. It refuses every other profile
and login, including the migration, installer and superuser logins.

It does not use the offline commands' `configure_operator_database`, whose
random `SECRET_KEY` cannot sign the command session's data or verify a
preview token from an earlier process. Instead it applies the web's
`django_signing` keyring through `SigningKeyring.django_settings()` (active key
and verify-only fallbacks) and the configuration authority store, Valkey and
database settings the web uses. Nothing else is assembled: no HTTP server,
download pool, worker, setup hold side effects or provider clients beyond what
a called service needs. Before any session use it compares its loaded
`django_signing` credential receipt with the receipt the running web published
(the proof `acknowledge-credential` checks) and refuses with exit 2 when they
differ, for example during a key rotation.

`get` and `post` then give the views they run the web's request
runtimes, through the web's own startup step
(`runtime_web.install_request_runtimes`): the authority runtime and the
Family runtime, whose keyrings are the web's `general_encryption`,
`family_code_mac` and `token_public` rings. No sign-in limiter is
assembled: the few Admin actions that consult one, such as user name
suggestions, answer as in a limiter outage (their 503, exit 3); Open
form's hand-off, which also consults it, is [excluded](#excluded-pages).
The Family directory and a Family's timeline decrypt codes with them, and
a Family email's retry or resend (#682) seals with them.
They are read at admission and checked against the web's published
receipts the same way (exit 2 when one differs or cannot be read, for
example during a rotation of these rings). A rotation holding the
credential key lock, or a database key inventory that moved past the
web's rings, refuses a retry's or resend's sealing inside the
transaction, which rolls back: exit 3 (`unavailable`). It never loads the
private token ring, which the web never holds. The files are already
readable by this process (the web's user and mounts), so this adds no
access. No session command loads a ring.

It holds at most one database connection and closes it between `--watch`
polls.

### Generic interface

The command line meets the ParishKit
[admin automation rules](../../automation/spec.md) (`AUTO-R-001` to
`AUTO-R-021`); they are not restated here. This section says how
Stewardship applies them.

- **Commands.** `pk-admin pages`, `get`, `post` and `help` run
  `pk-stewardship admin pages|get|post|help` through the host wrapper,
  with the shape the top-level spec's
  [generic interface](../../automation/spec.md#the-generic-interface)
  gives. The session commands `login start`, `login wait`, `logout` and
  `whoami` stay: they act on the automation session, not on a page.
- **Retired commands.** Every other area and verb, the `commands`
  catalog and `sessions` were deprecated (decision 21), and
  [#2780](https://github.com/epiphany40223/parishkit/issues/2780) removed
  them; an unknown command is a usage error (exit 2), and no new command
  is added. #2779 deleted the route-parity
  ledger (`admin_parity.LEDGER`) and its test, so a new `admin:` route
  needs no ledger entry and no command (`AUTO-R-001`).
- **Command-only reads and actions.** What a few retired commands offered
  that no page does (the latest-data export's request, the participation
  export's PNG chart, the Response dashboard's activity series, send
  markers, lists' lengths, email reach counts and Production or Testing
  choice, one Ministry's join or leave list, the submitted-date filters of
  the Additional information and Census changes reads and exports, Census
  changes' JSON Lines and Past campaigns' file names and checksums) went
  with them, with no replacement page (Administrator, 2026-12-07, on
  [#2780](https://github.com/epiphany40223/parishkit/issues/2780)).
- **Namespace.** Only `admin:` routes resolve, named by their URL name
  without the namespace (`delivery_control`, not
  `admin:delivery_control`). Family portal, sign-in and other routes do
  not resolve, and the [excluded pages](#excluded-pages) are refused as a
  usage error (`excluded`).

### Command shape

- The generic verbs come from the shared package (`AUTO-R-012`);
  `admin_cli` keeps only the session commands. `--config` and `--session-stdin` are required on every
  command, including `login start` and `login wait`; the wrapper supplies
  both.
- `ARG=VALUE` (in `get`) or `--arg ARG=VALUE` (in `post`) names a route
  argument or one of the page's own query parameters; any other is
  refused. No list of each page's query parameters exists (most views name
  theirs where they read them), and none is kept by hand, so the name is
  judged by the page as it runs
  ([#3805](https://github.com/epiphany40223/parishkit/issues/3805)). Most
  pages refuse a name they do not know themselves (`invalid`, exit 1). For
  a page that would ignore it, the command notes which names the page looks
  at and refuses a name it never did (`usage`, exit 2, with the names the
  page looked for), rather than print an answer without the filter; a view
  the page audits is still recorded. During a restore review the access
  gate answers before the page runs, so the command prints the review's
  page, whatever names were given. A name that a page goes through and
  passes over on purpose, for old links, is not refused, and the answer
  leaves it out: `start`, `end` and `zone` on Additional information
  (`information_queue`) and Census changes (`census_changes`), whose date
  filter is retired
  ([#1888](https://github.com/epiphany40223/parishkit/issues/1888)); the
  Response dashboard's retired `inactive` and `grain`; and Report emails'
  Past sends page of a report no longer listed. Identifiers are canonical
  UUIDs or the stable keys the pages use (schedule slot names, content
  kinds), never row positions or display labels.
- `FIELD=-` reads a free-text value (a reason, a note) from standard
  input after the preamble; at most one field per invocation may do so.
- A versioned record's version and a preview's token travel in the form's
  hidden fields, as on the page, so no `--expected-version` option exists:
  a form based on data that has changed is refused by the page's own
  out-of-date check (`stale_version`).
- The session's scope narrows what the views allow, as
  [scopes](#scopes) defines.

### Discovering pages

`pages [--search TEXT]` lists every `admin:` route, generated from the URL
resolver and the
[Admin navigation](../admin-portal/spec.md#admin-navigation) registry,
with its `name`, `title`, menu `group`, one-line `purpose`, the least
`role` that may open it, its `args` (today its route arguments only, not
the query parameters the page takes) and its `kind`. `purpose` is still
null for every route: it is to come from the
[help topics](../ui/spec.md#help) (`AUTO-R-004`). The kind comes from the
registry and naming rules, in this order:

- `page`: a route the navigation registry lists; it renders a page, read
  with `get`;
- `status`: a route a registered page polls, or one whose name ends in
  `_status` or `_counts`; a passive status read. An answer in JSON is
  printed under the document's `data` member, without `live`, so a
  `--watch` of it ends after one read; one in HTML (such as
  `mail_queue_status`) is printed as a page;
- `file`: a route whose name contains `download`, or a
  [page download](#uploads-and-downloads); written with `--out`;
- `action`: any other route; it accepts only a form's POST, reached
  through a form a page offers.

A page that shows Family-level personal data has `personal_data` true; an
[excluded page](#excluded-pages) is listed with `excluded` and its reason.
`--search` matches the title, purpose and name, case ignored. `help` prints
the verbs' usage and lists the [help centre's](../ui/spec.md#help) topics,
each with its name and title, and `help TOPIC` prints one as plain text, as
an Administrator reads it: its title, its summary and its body
(`AUTO-R-004`,
[#3805](https://github.com/epiphany40223/parishkit/issues/3805)). An unknown
topic is a usage error (exit 2). `get help_topic topic=TOPIC` reads the same
topic as a page, with its links. Home is
`index`; `get index` includes the menu. `pages` and `help`
read no database: they check the preamble's form and print.

### Output documents

`get` and `post` print one page document, schema `pk-page/1`, with the
members the top-level
[page document schema](../../automation/spec.md#page-document-schema)
lists. The session commands print a `pk-admin/1` document of their own
(`schema`, `command`, `correlation_id`, `ok`, `final`, `session`, and
`result` or `error` with its `code` and `message`). In Stewardship:

- `outcome.reason` is the page's closed refusal reason
  (`web.refusals.reason_of`), the value the
  [refusal entry](#refusal-entry) records; field errors carry the closed
  `web.contracts.ErrorCode` values under the form's own field names.
- `notices` are the page's messages and its in-page status and alert
  regions. A Review dialog's Apply
  ([review dialog](../ui-conventions/spec.md#review-dialog)) is a form like
  any other, with its signed token among its hidden fields: the review
  answer (the response to the page's Review, Save or Start) holds its own
  Apply form, named after the dialog's Apply form (such as
  `parish-review-apply`), with its target (the dialog's Apply address),
  action and `confirm` mark, and the dialog's script posts that form's
  fields. A page's own copy of the
  dialog's Apply form holds no review and is refused if posted.
- `outputs` lists the values the page shows for a person to read or copy
  that are not fields (an `<output>` element): the Backup encryption key
  change's challenge, by the name `challenge`.
- A `<time>` element gives its `datetime` (UTC ISO 8601), never the
  browser-local text the page's script would show.
- `live` is true while server-side work the page follows is running: a
  status region marks itself `data-live-running` only while a task, export,
  configuration change, key change, off-site check, send, campaign load or
  hold, figures being prepared, setup's last steps or a go-live step moves
  by itself, and System health while a Take a backup now request is
  waiting, held or running or a full refresh runs (#2830). A page that
  waits for the Administrator (a go-live step's failure, a step ready to
  confirm, a Production activation scheduled for its time) or only
  re-reads itself ([pages that update themselves](../ui-conventions/spec.md#pages-that-update-themselves):
  a list's timed re-read, a table region's redraw) is not live, though its
  page keeps updating itself in a browser.
- A filter form's Clear filters (the shared `filter-actions.html`) is
  named `filters=clear` and marked as clearing (`data-clear-filters`), so
  its form lists `kept` (its hidden fields not marked `data-filter` and
  its fields marked `data-view`, what `ui-v1.js` sends for Clear) and the
  submitter says `clears`. `get --from FILE --form table-filters --submit
  filters=clear` sends only those fields, as the page's script does;
  without `--submit`, Apply filters, the one submitter that sends the
  form's values, is the default.
- A form's `id` is the form's own `id`, else its hidden `action` value
  (as on Pause and resume mail); a form where neither is stable has an
  `id` of its own, and the guard test refuses a page with two forms of one
  id.
- Output never contains credentials, session secrets or digests, Family
  access tokens, cipher material, a CSRF token or exception text. A
  preview token is a signed, single-intent binding, not a secret (see
  [preview and confirm](#preview-and-confirm)). Family-level personal data
  follows [personal data on the command line](#personal-data-on-the-command-line).
- Warnings and structured logs go to standard error, never standard
  output.

An example, abridged, the response to the pause preview in the
[worked example](#worked-example) (texts illustrative):

```json
{
  "schema": "pk-page/1",
  "ok": true,
  "correlation_id": "<uuid>",
  "session": {"id": "<uuid>", "expires_at": "2026-12-20T15:04:05Z"},
  "page": {
    "name": "delivery_control",
    "args": {},
    "title": "Pause and resume mail",
    "group": "Mail"
  },
  "status": 200,
  "outcome": {"result": "none", "reason": null, "message": null},
  "notices": [],
  "live": false,
  "tables": [],
  "links": [{"text": "Mail queue", "page": "mail_queue", "args": {}}],
  "forms": [
    {
      "id": "preview_pause",
      "target": {"page": "delivery_control", "args": {}},
      "method": "post",
      "action_label": "Preview pause",
      "available": true,
      "reason": null,
      "confirm": null,
      "fields": [
        {
          "name": "reason",
          "label": "Reason for pausing live delivery",
          "type": "textarea",
          "required": true,
          "max_length": 1024,
          "value": "The office asked to hold mail until Monday",
          "errors": []
        }
      ],
      "hidden": {"action": "preview_pause"}
    },
    {
      "id": "confirm",
      "target": {"page": "delivery_control", "args": {}},
      "method": "post",
      "action_label": "Confirm pause of live delivery",
      "available": true,
      "reason": null,
      "confirm": "privileged",
      "fields": [],
      "hidden": {"action": "confirm", "preview": "<signed token>"}
    }
  ]
}
```

### Uploads and downloads

- **Uploads.** `FIELD=@PATH` names a host file for a file field (Parish
  logos, Campaign images, hosted files, a workbook). The container cannot
  read host paths, so the wrapper refuses a path that is a symbolic link
  or not a regular file, reads it once, refuses one over the page's
  limit, and sends it after the preamble on its own tagged line,
  `pk-admin-file/1 <field> <file name> <base64>`; the dispatcher hands it
  to the view as an uploaded file. `<file name>` is the path's base name
  with every character other than `A-Z`, `a-z`, `0-9`, `.`, `_` and `-`
  replaced by `_`, so it is one word. The wrapper does not know each
  page's limit, so it refuses a file over 32 MiB (the largest it carries)
  and the view applies the page's own limit. A staged upload belongs to the
  automation session, not to one command session, so a later invocation
  can finish it (#1865).
- **Downloads.** For a `file` route (an export's download; the page
  downloads its page's form posts are below) `get … --out
  FILE` streams the response's bytes, and nothing else, to standard
  output and its page document, with the file's size and SHA-256 digest,
  to standard error. The container sees `--out -`; what it streams may
  also be a page document or a rendered page (any `get` or `post` with
  `--out`, and the only way to read a personal-data page), and its
  standard error ends with a summary document that names the page, the
  outcome's closed words, any error code and the payload's `file` size and
  `sha256`, never the page's own text. A download is only the route's own
  200 answer; a redirect (an export not ready yet) is `not_available` and
  writes nothing. Any failure under `--out` writes no file, only its
  summary, except a watch's timeout or interruption, which keeps the
  documents already read; a success names its file even when it is empty.
  The wrapper refuses `FIELD=VALUE` for a secret field and `FIELD=@PATH`
  in a `get`, so neither a secret nor a host path reaches the container's
  command line. The wrapper writes the stream with `umask 077` and
  exclusive create to a temporary file beside the final name (in the
  export directory for a relative `FILE`, mode 0700, owned by the wrapper's
  account), checks the size and digest,
  hard-links it to its final name (which never overwrites) and removes the
  temporary name, and prints only the path, size and digest. A failed
  check, a failed download or an interruption (INT, TERM or HUP) deletes
  the temporary file. The wrapper refuses to stream to a terminal. A
  relative `FILE` is placed in the export directory: `--export-dir`, else
  `PK_ADMIN_EXPORT_DIR`, else `exports` in the
  [session directory](#session-file), which the wrapper creates. It is
  not under `<root>/reports`, the application's export store, whose web
  startup check requires mode 0700 exactly. `pk-admin exports clean`
  deletes only files the retired `export fetch` left and the temporary file
  of an `--out` run that was killed before it could remove it. It never
  deletes an `--out` file: that is the operator's to delete once used.
- **Page downloads.** An export its page's form posts and the view
  answers with the file itself (a `web.exports.page_download` view: the
  System logs, Limitations, Census changes, Pledges to enter, Ministry
  follow-up and Ministry leaders exports) is a `file` route too, read
  with that form's `post … --out FILE`, under the same guarantees: the
  view's own 200 answer is the payload and nothing else, from a
  full-scope session only. Without `--out` such a form is refused before
  anything is sent (exit 2), and `get` of one is a usage error (exit 2),
  since the view takes only its form's POST. Any other `post` under
  `--out` whose 200 answer the view marks as an attachment
  (`Content-Disposition: attachment`) is written the same way.
- An export is asynchronous, as on the page: `post` the export form, follow
  the status page it lands on with `get --watch`, then `get` its download
  with `--out`.

### Watching progress

`get PAGE --watch SECONDS` (2 to 300) re-reads the page and prints
newline-delimited JSON: one complete page document per read, with `final`
false until the last. The first read is the page's ordinary open; every
later read is passive (`X-ParishKit-Read: passive`), as the page's own
automatic reads are, so it records no view event the page's re-read would
not and never extends the sign-in. The interval's maximum keeps every read
well inside the command session's 60-minute idle limit. A watch stops
when:

- no work the page follows is running any more (`live` false; exit 0),
  which a page waiting for the Administrator, or one that only re-reads
  itself, shows at its first read;
- `--timeout` passes (default and maximum three hours, matching the
  progress pages' give-up limit; exit 7, `watch_timeout`, with the last
  document). The process log's `task_timed_out` WARNING
  (`timeout=automation_watch`, with the limit and elapsed seconds) also
  names the watched page (`watched_page`) and, for a page about one record,
  that record's UUID (`subject_id`)
  ([#807](https://github.com/epiphany40223/parishkit/issues/807); the
  timeout-logging rule is the operations specification's
  [observability and health](../operations/spec.md#observability-and-health) section);
- the process receives SIGINT (exit 7, `watch_interrupted`, with the last
  document and no traceback). `docker exec` forwards no signal, so the host
  wrapper starts a watch with a random token in its environment
  (`PK_ADMIN_RUN`), and on INT, QUIT, TERM or HUP sends SIGINT, through a second
  `docker compose exec`, to the container process whose environment holds
  that token. It starts that stop before anything else, reports its
  failure (waiting at most 10 seconds), and, after INT only, waits at most
  5 seconds for the final document (after HUP no terminal shows it, and
  TERM to the process group has ended what relays it). A wait given up at
  its limit, with what was waited for, the limit and the elapsed seconds,
  and every value the stop or the wrapper refused to signal, go to
  standard error and to the wrapper's own log (`SESSION_DIR/pk-admin.log`,
  owner-only, appended; `--log-file` or `PK_ADMIN_LOG_FILE` overrides it),
  as PS-R-014 and PS-R-007 of the
  [process-safety spec](../../process-safety/spec.md) ask; a log that
  cannot be written changes nothing else. The watch's docker
  client and the stop command run in their own sessions (`setsid -w`, where
  it works), so the terminal's SIGINT, on which `docker compose` exits at
  once, cannot cut that document or a second Ctrl-C the stop off. It then
  stops its own processes and exits 130, 131, 143 or 129
  ([#598](https://github.com/epiphany40223/parishkit/issues/598)). Only a
  watch, a passive read, is signalled; any other interrupted command runs
  to its end in the container, so a write never becomes an unknown outcome;
- the automation session ends or expires (exit 5);
- a database or Valkey outage interrupts a read (exit 3, `unavailable`,
  with no last document; read again).

`--watch` is only for `get`, and `--timeout` without `--watch` is a usage
error (exit 2), never ignored. Each read re-checks that the automation
session is live. The heartbeat (see [command sessions](#command-sessions))
renews only a command session that is still live, so it never revives one
that ended or idled out.

### Exit codes and errors

The top-level [exit codes](../../automation/spec.md#exit-codes) apply.
Stewardship's `error.code` values within them:

| Exit | `error.code` |
| --- | --- |
| 1 | `denied`, `invalid`, `stale_version`, `not_available` |
| 2 | `usage`, `excluded`, `personal_data`, `configuration`, `credential_mismatch` |
| 3 | `unavailable`, `busy`, `internal` |
| 4 | `confirmation_required` |
| 5 | `session_missing`, `session_ended`, `pairing_pending`, `pairing_expired` |
| 6 | `outcome_unknown` |
| 7 | `watch_timeout`, `watch_interrupted` |

The view's answer maps in this order, and the first match wins:

- before the view runs: `StartupBusy` is 3 (`busy`); `LimiterUnavailable`,
  Valkey errors, a database connection failure and `AuthorityChanging` (a
  configuration change activating) are 3 (`unavailable`); usage errors,
  other `ConfigError` raised during admission and a keyring this process
  must load that differs from the running web's (the signing keyring at
  admission; the Family keyrings named under
  [process admission](#process-admission-and-database-login)) are 2; a
  missing, ended, expired or revoked automation session, a host mismatch,
  a command session ended by a role change, or pairing not finished is 5;
- a page load the web's error handling turns into a redirect to sign-in
  (`login`; a view's 403 for an ended session becomes one,
  [#2058](https://github.com/epiphany40223/parishkit/issues/2058)) is not
  followed: the dispatcher re-runs the automation session's admission
  check itself, and reports `session_ended` (5) only when that check now
  refuses the session; otherwise the redirect is `denied` (1);
- in a `post`, a redirect to sign-in, whether it is the POST's own answer
  or a later hop, is not followed either, and is 6 (`outcome_unknown`),
  never 5 or 1: the POST was sent, and its session may have ended while
  the view was saving, so the caller reads the page again before retrying
  (the top-level [exit codes](../../automation/spec.md#exit-codes));
- a page the view renders with a refusal or field errors is 1, with the
  page's reason: a denied capability or role is `denied`; field errors
  are `invalid`; the page's out-of-date refusal, or an expired or stale
  preview token, is `stale_version`; a page or record not available now
  (an unknown task or campaign, no current campaign, a 404) is
  `not_available`, and so is an action that met another change being
  applied and did nothing (`error.reason` `site_busy`,
  [#4099](https://github.com/epiphany40223/parishkit/issues/4099)), or a
  resume of mail, or a release of held messages, that something has to be done
  for first (`resume_refused`, whose notice says what,
  [#4111](https://github.com/epiphany40223/parishkit/issues/4111)), or a sample
  test asked for in Testing, which has another test (`sample_in_testing`,
  [#4168](https://github.com/epiphany40223/parishkit/issues/4168)), or any test
  email asked for, or a page or change that is locked, while go-live runs
  (`go_live_running`,
  [#4186](https://github.com/epiphany40223/parishkit/issues/4186),
  [#4302](https://github.com/epiphany40223/parishkit/issues/4302)), or a failed
  email sent again while a change to the campaign's email waits to be applied
  (`change_waiting`,
  [#4122](https://github.com/epiphany40223/parishkit/issues/4122)), as are a report's
  Send now and the retry of a failed preparation
  ([#4129](https://github.com/epiphany40223/parishkit/issues/4129)), or a report
  email sent again whose recipient a waiting change takes away (`recipient_leaving`,
  [#4137](https://github.com/epiphany40223/parishkit/issues/4137),
  [#4144](https://github.com/epiphany40223/parishkit/issues/4144)), or any other
  email that can't be sent again now (`send_again_unavailable`,
  [#4296](https://github.com/epiphany40223/parishkit/issues/4296)).
  After a `post`, a page that draws its refusal in place
  also gives its own reason in `error.reason`, such as `stale_page`, or
  `expired_preview` for a Confirm on Pause and resume mail whose preview no longer
  holds ([#4296](https://github.com/epiphany40223/parishkit/issues/4296)). A
  refused `get` takes its code from its status, as a `post` does (400
  `invalid`, 409 `stale_version`), but some pages that are unavailable
  rather than out of date, also a 409, are `not_available`: one the menu
  greys out right now, Create the campaign when no first campaign can be
  created, an export whose Testing rehearsal has ended
  ([#3762](https://github.com/epiphany40223/parishkit/issues/3762)), and, while
  go-live runs, Preview and test email
  ([#4186](https://github.com/epiphany40223/parishkit/issues/4186)) and the
  [pages locked then](../admin-portal/spec.md#go-live-page)
  ([#4302](https://github.com/epiphany40223/parishkit/issues/4302));
- any 5xx answer to a `get` is 3 (`unavailable`); for a `post` see below;
- an exception that leaves the view uncaught is classified before it
  becomes a 500: a database guard's refusal (SQLSTATE class 23, 42501 or
  P0001) and `PermissionError` are 1 (`denied`), `ValueError` and
  `ConfigError` 1 (`invalid`), `StaleRecordError` 1 (`stale_version`), and
  an unknown campaign, or in a `get` any missing row, 1 (`not_available`);
  `StartupBusy` is 3 (`busy`); `AuthorityChanging`, `LimiterUnavailable`,
  Valkey errors, and a connection failure, too many connections, a lock or
  statement timeout or a serialization failure raised before the action's
  commit are 3 (`unavailable`). In a `post`, once the view has been
  called, an exception that would be 3 is 6 (`outcome_unknown`) instead,
  since the view may have committed, unless it surely changed nothing
  (below);
- any other unexpected exception in a `get` is 3 (`internal`; retry
  at most once, then report it); in a `post`, that, a 5xx answer except a
  503 that surely changed nothing, or any other error after the view may
  have committed, is 6 (`outcome_unknown`);
- anything else is 0, with the outcome the page shows.

On failure `ok` is false and `error` holds `code`, that code's fixed
`message`, the page's own words as `detail` when it shows a refusal (never
exception text or paths), and the request key or receipt when one exists.
A refusal says that nothing was done or sent only where exit 1, 3 or 4
guarantees it.

So in a `post`, a 503 or an outage above is 3 only under the shared
[exit code](../../automation/spec.md#exit-codes) rule, else 6 (#3754). A
Stewardship view whose posts only read (a report's filters or download, a
lookup, a preview) says so itself (`web.refusals.only_reads`), naming the
fields of a post that does change something, such as a worklist's decision.
Any other view that ran and surely changed nothing marks that one answer
(`web.refusals.nothing_changed`), never a database error's.

### Django session reuse

A few views keep state in the Django session between requests (a staged
upload, a wizard's earlier steps, a flow's remembered choice), so one
automation session keeps one Django session's worth of view state across
its invocations, as a browser keeps one across its requests:

- Each invocation still opens its own [command session](#command-sessions).
  Its Django session starts with the view state the automation session's
  previous invocation left, and the state it leaves is kept for the next.
- Only view state carries over. The admission keys (the automation marker,
  the automation session UUID, the scope, the recovery epoch and the
  authority fingerprint) are written by each invocation's admission and
  never read from the carried state.
- The state belongs to one automation session: it is never shared with
  another automation session or a browser session, and holds no secret, key
  or credential value (as on the web). Once the automation session has
  ended nothing reads it again (admission refuses the session first), and
  it is deleted as said below, by the
  [maintenance task](#maintenance-task) at the latest.
- Two invocations of one session at once share it as two browser tabs
  share one session: the last write wins, and the pages' own signed tokens
  and version checks refuse a step that is no longer current.

**Where it is kept** (#2779). The state is one row of the existing
`django_session` table, written through the Admin session store, so it
needs no schema change:

- **Key.** Its Django session key is the first 32 hexadecimal digits of
  HMAC-SHA256 keyed with the session secret over the fixed text
  `parishkit-admin-view-state/1`, and, as for every Admin session, the
  table holds only that key's digest
  ([#995](https://github.com/epiphany40223/parishkit/issues/995)). So
  only a process holding the secret can name the row: another automation
  session's secret names another row, and a browser cannot present the
  key as a cookie without the secret. No Admin or Family session row
  names it, so no admission ever accepts it as a sign-in, and the Family
  cookie path refuses every key of the stored digest's form.
- **What carries.** At admission the command session's Django session
  starts with the row's data, less the admission keys (`principal`,
  `recovery_epoch`, `authority_fingerprint`, `automation_session`,
  `automation_scope`) and Django's own keys (those starting with `_`). At
  exit, `get` and `post` write the command session's data, less the same
  keys, back to the row in one upsert, or delete the row when nothing is
  left.
- **Lifetime.** Each write sets the row's expiry to twelve hours later (a
  browser's Admin session's absolute lifetime), never after the automation
  session's deadline, so the state lapses twelve hours after the last
  invocation that kept it.
- **Deletion.** `logout` deletes the row in its own transaction. An
  invocation that finds its session ended, at admission or when it writes
  at exit, deletes the row instead of writing it; the write locks the
  session row (`FOR SHARE`) and checks liveness, so it never re-creates
  the row after an ending has committed. Any other ending (a revocation on
  Automation access, a role loss, a restore) leaves a row that nothing can
  read; the maintenance task's anonymous-session cleanup deletes it once it
  has expired, at most twelve hours after the last invocation.

### Worked example

Pausing live mail from the host, as an assistant with a full-scope session
would (output abridged):

```console
$ pk-admin pages --search pause
{"schema": "pk-pages/1", "pages": [{"name": "delivery_control",
  "kind": "page", "title": "Pause and resume mail", "group": "Mail",
  "purpose": null, "role": "Administrator", "args": []}]}
$ pk-admin get delivery_control > controls.json
$ pk-admin post --from controls.json --form preview_pause \
    reason='The office asked to hold mail until Monday' > preview.json
$ pk-admin post --from preview.json --form confirm
{"schema": "pk-page/1", "ok": false, "error": {"code":
  "confirmation_required", "message": "..."}, ...}
$ echo $?
4
$ pk-admin post --from preview.json --form confirm --yes
```

`get` shows the page's forms, including `preview_pause` with its required
`reason`. Posting it returns the page with the preview and the `confirm`
form ([the example above](#output-documents)), whose hidden fields carry
the signed token. That form confirms a privileged action, the pause, so
it is refused without `--yes` and nothing changes. With `--yes` the view
re-checks the token, authority and versions exactly as for the page,
pauses delivery, records the `admin_cmd_post` and `automation_fresh_gate`
events and the `fresh_gated` notice, and the document of the page it
lands on has `outcome.result` `saved`. `get mail_queue_status --watch 10`
then shows the queue, and follows it while anything is still on its way;
paused email is not, so right after a pause it often ends at the first
read (exit 0). (The Mail queue page itself, `mail_queue`, shows personal
data, so without `--out` it is exit 2, `personal_data`.)

### Correlation and logging

Each invocation has its own correlation ID, printed in the output and bound to
every log record, audit event and task it causes, so the
[system logs](../admin-portal/spec.md#logs) can filter one command's effects.
Structured logs go to standard error at INFO and above. Every wait (pairing,
`--watch`, lock waits) has a stated limit, and a timeout logs what was waited
for, the limit and the elapsed time.

An error that ends as `internal` or `outcome_unknown` also logs one ERROR
failure line (#612): `startup_rejected` before admission finished and
`task_failed` after it, with the invocation's `correlation_id`, its
`failure_kind` and its
[`error_class`](../operations/spec.md#observability-and-health), never
exception text. The shared correlation ID joins the line to the document,
whose shape does not change; with debug logging on, the traceback follows.
Through the host wrapper, standard error reaches the operator's terminal,
not the web container's log, so the operator reports that line with the
document.

#### Durable failure entry

A failure inside the admitted command also leaves one durable ERROR entry in the
[system logs](../admin-portal/spec.md#logs) (#617), so it is not lost with the
operator's terminal: event `admin_command_failed`, schema `failure`, under the
invocation's correlation ID. Its context holds only closed values: `failure`
is `admin_command` (`internal`: nothing changed) or
`admin_command_outcome_unknown` (`outcome_unknown`: a change may have been
made), `failure_kind` is the category, `command` is the verb (`get` or
`post`) and `page` is the page's URL name (`delivery_control`), a key of
its own (#2892), kept only when it names a registered Admin page; a
session command gives its own name as `command` (such as `whoami`) and
has no `page`. Python checks both against their closed lists, and the
database their shapes (see the
[allow-list](../operations/spec.md#admin-input-refusals)). System logs reads
the two together as typed: `command: post delivery_control`. It never holds
exception text, the exception's type, arguments, the
session, the actor or personal data. It is written while admission still
holds the startup lease, after the command's own connection is closed, on a
private short-lived connection with the web login and short connect,
statement and lock limits. ERROR opens no incident. Writing it is best effort:
if it fails, one WARNING `admin_command_failed` line with its category goes to
standard error, and the document and exit code are unchanged. A failure
before admission has no admitted database login and stays on standard error
only.

#### Refusal entry

A refused command leaves the same
[`admin_input_refused`](../operations/spec.md#admin-input-refusals) entry a
refused Admin page does
([#1403](https://github.com/epiphany40223/parishkit/issues/1403)), with the
same allow-list, levels, cap, write limits and never-raise rule, so both
surfaces read alike in the
[system logs](../admin-portal/spec.md#activity-groups).

Here admission means the process's startup admission: the admitted web
profile and its database login, and the command session loaded. The page's
own checks that follow (principal, capability, object scope, mode; see
[same checks as the page](#same-checks-as-the-page)) run in the view, so a
capability denial is a refusal after admission.

- **Exit 1** (`denied`, `invalid`, `stale_version`, `not_available`): the
  view that refused writes its own entry, exactly as for the page, with
  its `route`, `codes`, `fields`, `reason`, level and allow-list, the
  session's Administrator as actor and the invocation's correlation; the
  dispatcher writes no second one. An exit-1 refusal the command line
  makes itself after admission, before the view runs (a read-only session
  refused a `post` before anything is sent, or a redirect to sign-in for a
  session that is still usable), has the dispatcher's own entry, with the
  same actor and correlation, and `command` (the verb) and `page` (the
  page's URL name, when registered) in place of `route` (#2892). Before
  #2892 this entry held the verb and the page in one `command` value
  (`get index`), so only pages whose names contain `_` lost it; those
  older entries remain and read as before. System logs search matches each
  value on its own, so typed text such as `get index` finds only the older
  entries; a search for the page name (`index`) finds both. An exit-1
  refusal before the Administrator is known (no session, or refused before
  admission) has its line only. A session
  command's own refusal has its own entry, with `command` in place of
  `route`.
- **Exit 2** never writes a durable entry, wherever it is raised: a usage
  error (an unknown or excluded page, form or field, a hidden field set, a
  personal-data page without `--out`, a query parameter the page never
  looked at) is the command line's own check, not the page's refusal of
  input, and
  `configuration` and `credential_mismatch` are not input. The shared
  codes `excluded` and `personal_data` are logged with reason `usage`.

Every exit-1 and exit-2 refusal first writes one structured
`admin_input_refused` line to standard error, with the same allow-listed
keys: exit 1 at the entry's level, naming the actor when one is known,
even when the durable write cannot be made; exit 2 with reason `usage`
(INFO), `configuration` or `credential_mismatch` (WARNING), never the
arguments and never an actor, with `command` (the verb) and `page` (the
page, when it is a registered one). Other exits are not input refusals and
are not
recorded as one. A refused automation session (exit 5) is recorded by
`automation_session_refused`
([audit attribution](#audit-attribution)), not by
this entry.

The command line's own entry (a session command's, or a generic verb's)
names the session's
Administrator as actor, as for
[audit attribution](#audit-attribution), and the invocation's correlation.
It is written on the same kind of private
short-lived connection the failure entry above uses, opened after the
command's own connections are closed, so the process still holds one
connection at a time; the mode is read before they are closed. The lock,
the count and the insert run in one transaction on that connection, with
the page's 2-second statement and 1-second lock limits. The failure
entry's own rules are unchanged: it still names no actor.

## Authorization, confirmation and audit

### Same checks as the page

`get` and `post` run the page's own view, so its admission runs as written,
in the same transaction order, on the command session: current principal
and capability (for example `CONFIGURE` for refresh and schedules,
`BACKGROUND_WORK` for task retries, `CAMPAIGN_REPORT` for campaign reports,
`SYSTEM_LOGS` for logs), object scope, current campaign and runtime mode,
the form's own field whitelist, then the domain function and its SQL
guard. The automation scope is checked in the seam and can only narrow the
result. Browser-specific defenses (CSRF, `SameSite` cookies) are replaced
by the automation channel check (see [in-process dispatch](#in-process-dispatch));
no web request can select the command path. A view that records activity
(`activity=True`) records it on the command session as a page action does.

### Fresh-gated actions from the command line

The name is historical: before
[#1547](https://github.com/epiphany40223/parishkit/issues/1547) these
actions needed a Google sign-in within the last five minutes on the page.
No Admin action checks a sign-in's age any more (see
[identity and session security](../architecture/spec.md#identity-and-session-security)),
so "fresh-gated" now simply means a privileged action, and the
`automation_fresh_gate` event and the `fresh_gated` notice keep their names
for compatibility. A **full-scope, live automation session** takes these
actions through `post`, with `--yes`
([command-line confirmation](#command-line-confirmation)) and no browser
step:

- the delivery controls: pause (including the emergency pause), resume and
  closed-campaign resolution;
- the Mail queue's Stop this send and Send to the rest;
- chosen-Family test sends, from their page or with a Family's
  [Send to the Testing recipient](../reports/spec.md#send-to-the-testing-recipient)
  form (`family-link-email-<family>` on `timeline` or `family_directory`);
- Update ParishSoft's Apply (not Run again's);
- the decisions on Held emails (a personal-data page, so with `--out`),
  and the decisions and the release on the Restore review page, which no
  session can reach after a restore ([session rules](#session-rules));
  their previews need no `--yes`;
- Family portal maintenance (closing and reopening the Family portal);
- the Production confirmation;
- pre-start withdrawal;
- integration key replacement, finish switching and the backup key change
  (see [secret replacement](#secret-replacement));
- the [System health](../admin-portal/spec.md#health-actions) actions
  (ADM-13): take a backup now, accept a large ParishSoft change once,
  turn off debug logging, and allow it again. None of them was built
  before PR 5 (ADM-13 PR 3 to PR 6), so PR 5's migration amended no
  ADM-13 guard, and each action's SQL guard accepts
  `stewardship_automation_fresh_v1` from the start (see
  [shared rules for health actions](../admin-portal/spec.md#shared-rules-for-health-actions)).
  Clearing a halted mail sender (ADM-13 PR 4a) came after the recent
  sign-in requirement was removed
  ([#1547](https://github.com/epiphany40223/parishkit/issues/1547)), so it
  is not on this list: its guard needs only a live session;
- the code and financial reads and files
  ([#547](https://github.com/epiphany40223/parishkit/issues/547)): creating
  a Family-directory, mail-merge, Family timeline or financial export,
  and the campaign archive workbook
  ([#1018](https://github.com/epiphany40223/parishkit/issues/1018) part (a));
- integration setting changes (including removing an integration) and
  starting Testing cleanup
  ([#547](https://github.com/epiphany40223/parishkit/issues/547)).

In Python, `sign_in_instant` (in `accounts.sessions`) takes the caller. For a
web caller it returns the admitted session's Google sign-in instant, whatever
its age. For an automation caller it locks the automation session row
(`FOR SHARE`), requires it live and `full`, records the
[audit event and notice](#notifications), and returns the command session's
`authenticated_at`, which the domain function writes into its record as the
page writes its session's sign-in instant. A read-only or no-longer-live
session is refused (`denied`). The view itself calls it, so the check runs
as on the page. For an automation caller, its recording call (not a
passive `record=False` check) also refuses, before anything changes, when
the invocation was not given `--yes` (`confirmation_required`, exit 4).
So a preview step, which changes nothing, must use the passive check,
and only its confirm records: a preview needs no `--yes` and records no
`automation_fresh_gate` event. This is a page requirement, which the
System health, Restore review and Held emails previews keep.

Testing cleanup is also irreversible, and needs `--yes` like the other
fresh-gated actions. The Production confirmation needs only completed
cleanup, not a sign-in after it. The first design's per-action browser
approval for cleanup, confirmation and withdrawal is removed.

### SQL guards that accept automation sessions

Each SQL guard for these actions admits a row only when a live
`stewardship_portal_session` of the actor (unrevoked, unexpired, active in the
last 60 minutes) has, where the guard binds one, `authenticated_at` equal to
the row's recorded instant, whatever its age. When that session is a command
session (it has a `stewardship_automation_login` row), its automation session
must also be live and full scope (`stewardship_automation_fresh_v1(login,
actor)`), so a read-only, revoked or expired automation session is refused in
SQL as well as in Python. Before #1547 the guards instead required the
instant to be within the last five minutes or that live full-scope
automation session; frozen migration 0114
(`stewardship_accounts.0027_no_sign_in_age`) re-created the thirteen guards
without the age clause, under the
[post-launch schema policy](../operations/spec.md#post-launch-schema-policy).
The command-session rule holds in every one of them, restore decisions and
staged setup credentials included. The secret request guards keep their
own tie to the automation session (see [secret replacement](#secret-replacement)).
Frozen migration 0123 (`stewardship_accounts.0028_sign_in_leftovers`,
[#1550](https://github.com/epiphany40223/parishkit/issues/1550)) dropped
`stewardship_automation_fresh_principal_v1(principal, instant)`, which no
guard called after 0114, with its grants. It also made an Admin session's
sign-in instant (`authenticated_at`) immutable: only the retired step-up
sign-in moved it, and a new sign-in issues a new session. The recorded
sign-in columns stay, as audit evidence that several guards still bind to
the live session.

### Secret replacement

Integration key replacement and the backup encryption key change run from the
command line (decision 15) through the same views, validation, sealing,
confirmation and audit as the portal, and the same
[credential installer protocol](../../../guides/stewardship-credential-installers.md),
unchanged. The database and `sign_in_instant` side below is built (PR 5a),
and so is the wrapper's secret input
([#463](https://github.com/epiphany40223/parishkit/issues/463)), which
`post --secret` uses; the per-page commands that first used it
(`integration key replace` and the `integration backup-key` steps) are
retired (#2779).

- **Through `post`.** A field whose value the wrapper must read itself (the
  integration key on Integration settings, and the public key and proof
  code of the backup key change) takes its value only as `--secret
  FIELD=PATH` or `--secret FIELD=-` (standard input), never as
  `FIELD=VALUE` or `FIELD=@PATH`: the dispatcher refuses either with exit
  2, and refuses `--secret` for any other field. The wrapper reads the
  value exactly as the bullets below say (the path and descriptor checks,
  the terminal handling, the limits, the tagged line and the public key's
  `PRIVATE KEY` refusal), with its `secret_field_row` table keyed by field.
  There is no prompt, so a piped value needs no `--yes` of its own; the
  form's own `--yes` rule applies. Below, "a key file" is `--secret
  FIELD=PATH` and "standard input" is `--secret FIELD=-`.
- **The fields.** All three are on `integration_settings`: `candidate`
  (the integration key; `pk-admin-secret/1`, 128 KiB; a password input for
  most targets but a textarea for Google Workspace's JSON), `public_key`
  (`pk-admin-public-key/1`, `backup_key.MAX_KEY_TEXT`; from a file only)
  and `code` (`pk-admin-proof/1`, `backup_key.MAX_FIELD`). The adapter
  declares them (`StewardshipAdapter.secret_fields`), not their input
  type, so the declaration also drops their values from page documents
  and masks them in `--html` and `--text`; the wrapper's rows are keyed by
  field alone, and the command checks the page, the tag and the limit (a
  test keeps the two tables equal). A value may be one byte over its limit,
  so the page refuses a longer one in its own words; a value that is not
  UTF-8 is `invalid` (exit 1), never quoted.
- **One value, once.** The wrapper takes one `--secret` per invocation,
  only with `post`, and never with a `-` input of another field: standard
  input then carries the value. An empty or blank value is a usage error
  (exit 2) and nothing is sent: on the page a blank key field means "keep
  the current key". The public key is read from a file only
  (at most `backup_key.MAX_KEY_TEXT`, 16,384 bytes, #2548: not the
  4,096-character key limit itself, so a private key, even as bare
  base64, arrives whole and the command's parser names it first, in the
  order of the operations specification's
  [admitted public keys](../operations/spec.md#admitted-public-keys)).
  The retired commands' `--secret-file`, `--secret-stdin`,
  `--public-key-file`, `--code-file` and `--code-stdin` are refused (exit
  2) with a pointer to `post --secret`, and the container's own
  `--public-key-stdin` is refused from the operator. The rest of this
  section says "key" for any of the three values.
- **Reading a secret file.** A key file (`--secret FIELD=PATH`) first refuses a path that
  is a symbolic link or not a regular file (`test -L`, `test -f` and not
  `test -p`), so opening a FIFO cannot block, then opens the file once
  (`command exec 3<"$path"`, so a failed open is a refusal), checks the open
  descriptor, not the path (`test -f /dev/fd/3` and `stat -L` of
  `/dev/fd/3`: a regular file owned by the wrapper's account with no group
  or other permissions, 0600 or stricter, and no larger than the page's
  limit), and reads only descriptor 3, so the file read is the file
  checked. Any failed check exits 2. The value is never an argument. POSIX
  `sh` has no `O_NOFOLLOW`, so a symbolic link swapped in between the path
  checks and the open is followed (what is read must still pass the
  descriptor's checks), and a FIFO swapped in blocks the open; both need
  write access to the key's directory, which the operator guide says to
  keep private. The wrapper reads GNU `stat` on
  the host and BSD `stat` on developers' machines, as it does for the
  session directory.
- **Reading standard input.** `--secret FIELD=-` from a terminal turns echo off
  (refusing with exit 2 if it cannot; restored by the `EXIT` trap on every
  exit path, an interruption's included) and reads until Ctrl-D, so a
  multi-line Google Workspace service-account JSON can be pasted; echo comes
  back on afterwards. At a terminal the wrapper never
  returns before the key is read to its end: if the command ends first (a
  refusal such as Staff's `denied`, an ended session, the web container or
  docker missing), the operator may still be pasting, and a returned shell
  would run the key as a command and keep it in its history. So the
  wrapper stops the writer's key reader (`head`, found by walking the
  input writer's process tree while the writer is still a running job,
  never by a PID kept in a file, which could name a process already reaped:
  PS-R-009 and PS-R-011 of the
  [process-safety spec](../../process-safety/spec.md#signalling);
  so the wrapper needs pgrep, and without it every command but
  `exports clean` is refused with exit 2 before anything starts), keeps
  echo off, says that the command ended and that what is pasted is
  discarded, reads the terminal to Ctrl-D and discards
  it, and only then exits. A paste longer than the limit is treated the
  same way: the key reader stops one byte past it (`dd` counts what it
  passed), so the rest of the paste is read to Ctrl-D with echo off and
  discarded, and the command refuses the key. Reading the key before the command runs instead
  would need somewhere to hold it while the command starts, and the value
  never goes into a variable or a file, while the pipes cannot hold a
  key of the page's limit. Canonical-mode terminals bound one input line
  (1024 bytes on macOS, 4096 on Linux), so a Google Workspace JSON key,
  whose `private_key` line is longer, is given as a key file on macOS.
  The operator guide warns against `echo <key> |`
  and other forms that leave the value in shell history or the process list.
- **Passing it in.** The wrapper sends the value as one line after the
  preamble, `pk-admin-secret/1 <base64>`, by piping descriptor 3 through
  `head -c` (the page's limit plus one byte) into `base64` and `tr -d '\n'`
  (never `$(cat …)` or a shell variable), into the input FIFO the wrapper
  already writes the preamble to; the value passes only through pipes, never
  through an argument, the environment or a file (a FIFO holds no data on
  disk), so the work directory never holds it. The wrapper runs without
  `xtrace` and with its core size limit at 0 (`ulimit -c 0`, for `head` and
  `base64` too), and the command sets `RLIMIT_CORE` to 0 before reading, as for
  every command. The wrapper refuses a file over the limit; piped or typed
  input is bounded by `head -c`, and the command refuses a decoded value over
  the limit. A line that is not the wrapper's (missing, mistagged, not
  base64, too long) is a usage error (exit 2) that names no part of it. The
  operator guide explains that Ctrl-D ends input at the start of a line (or
  twice mid-line).
- **Normalizing.** The command decodes the value and normalizes it with the
  page's own `InlineCredentialForm`: UTF-8 decoding (other bytes are
  `invalid`, naming no field), a NUL refused, and surrounding whitespace
  stripped for every target except `google_workspace`, whose JSON is kept
  as given. An empty or blank key never gets this far ("One value, once"
  above). A Google Workspace or Slack key then gets the page's format
  check under the deployment profile (`admit_candidate`). It is sealed in
  process as the receiving view does and the plain value dropped; it is
  never written to output, logs, exceptions or the audit trail.
- **Key replacement.** A `post` of the integration settings page's Save
  with `--secret candidate=…` (`parishsoft`, `google_workspace` or `slack`;
  `google_workspace` holds the mail key; Slack's token and channel go
  together, as on the page) runs the page's validation and, with `--yes`,
  submits the sealed request at once, with any other setting the same
  `post` changes: no review comes between, as the browser's review never
  takes the key. A ParishSoft key with a refresh schedule change is
  refused (`invalid`): save the schedule first. The form carries no `confirm`
  mark, but without `--yes` the post is refused (exit 4) and the key is
  not replaced. `get` of the
  page with `--watch` follows staged, testing, installing and acknowledged
  progress, and the page's **Finish switching to the new key** review
  dialog (#1568) is a form like any other. A failed or expired change
  leaves the old key installed, as on the page. Each records the
  `policy_change` notice ([notifications](#notifications)). The
  `integration key replace`, `integration key finish-switching-preview`
  and `integration key finish-switching` commands are retired (#2779).
- **Backup key.** Three steps, as on the page, each a `post` of the form
  the previous step's response offers: the challenge step takes the PEM
  public key `openssl` wrote and returns the proof-of-possession challenge
  with the page's fixed `openssl` commands; the preview step submits the
  proof; and the confirm step, with `--yes`, makes the same configuration
  request and `backup_key_replaced` security event as the page (the
  retired `integration backup-key challenge`, `preview` and `confirm`
  did the same).
  The paths are host paths the container cannot read: the wrapper reads the
  public key file and the proof code (file or terminal) exactly as it reads a
  secret, and sends each after the preamble on its own tagged base64 line,
  `pk-admin-public-key/1 <base64>` and `pk-admin-proof/1 <base64>`. A
  public key file that contains `PRIVATE KEY`, in any case, is refused
  first, whatever its length and before anything is sent, with the
  admitted-key list's `key_private` message and code. Otherwise the
  wrapper sends at most `backup_key.MAX_KEY_TEXT` bytes of it plus one,
  and the command's parser refuses as the page does, in the list's order
  (a bare-base64 private key is `key_private`, then anything over 4,096
  characters is `key_too_long`). A code file over 200 bytes is refused by
  the wrapper (exit 2). A longer code typed or piped, and a value that is
  not UTF-8, are `invalid`, naming no field. None is ever quoted.
  Its configuration request records the session's sign-in instant through
  `sign_in_instant`, as the page does, and needs no SQL change.
- **Setup wizard credentials** stay with the one-time first-Admin wizard,
  which is an [excluded page](#excluded-pages); its
  offline counterpart is `pk-stewardship bootstrap`. As defense in depth,
  `setup_credentials` refuses an automation caller outright.

Every call site of these flows (`integration_credentials`,
`integration_selection_views`, `integration_views`, `backup_key`, and
`admit_admin_action` for `SECRET_REPLACEMENT`) records the sign-in instant
through the caller-aware `sign_in_instant`, so a full-scope session runs them
as it runs the other
[fresh-gated actions](#fresh-gated-actions-from-the-command-line).
`DESTRUCTIVE_CONFIRMATION` has no caller today; a later workflow that uses it
decides in its own specification whether automation may.

A request made through an automation session records that session in
`stewardship_secret_request.automation_session_id` (frozen migration 0125,
[#1763](https://github.com/epiphany40223/parishkit/issues/1763)); a browser
request records none (NULL, as every request made before 0125 does). Python
sets it only for an automation caller, from the admitted caller, never from
the request's input. Two secret request guards check it:
`stewardship_sealed_intake_admission_v1` (on insert of a
`stewardship_secret_request`) and `stewardship_secret_state_v2` (at the
staged-to-testing step, run as the target's installer login
`pk_stewardship_credential_<target>`). For a request that names a session,
both call `stewardship_automation_request_live_v1(session, requested_by,
instant)` (`SECURITY DEFINER`, granted to the web and the parishsoft,
google_workspace and slack installer logins, never to PUBLIC): the session
must be live, of full scope, the requester's and hold the request's recorded
sign-in instant. So a request made through an automation session that was
revoked or expired before the installer's test does not move to testing (it
expires and is cleaned up), and that session can stage no other. Only the web
or the schema owner may insert a request that names a session, and only those
three targets take one; any other login or target is refused. A request that
names no session gets no automation check, so a browser session's key
replacements never depend on the automation sessions it approved. The
recorded sign-in instant may be of any age (#1547). Intake checks a named
session whatever the required consumers; staged-to-testing still refuses
empty required consumers, and every other condition stays. A setup install's
request names no session, so 0114's skip of the automation check for a live
setup install is gone with the check it skipped. The named session cannot
change after intake. Python's check (`sign_in_instant`) still requires the
live full-scope session at submission, under the intake lock and again under
the work lock.

Before #1547 the guards refused an instant older than five minutes unless
`stewardship_automation_fresh_principal_v1(requested_by, instant)` admitted a
live full-scope automation session with that instant. Migration 0114 removed
the age check and called `stewardship_automation_instant_ended_v1(requested_by,
instant)` instead, which refused an instant once every full-scope automation
session holding it had ended. Because an automation session records its
approving browser's sign-in instant, that also refused the browser session's
own requests until the Administrator signed in again; 0125 replaced it with
the named session and dropped it.

The setup guards (`stewardship_setup_install_binding_v1`,
`stewardship_setup_secret_guard_v1`) do not change.

### Command-line confirmation

The top-level rule `AUTO-R-010` applies: there is no prompt, and a form
that needs confirmation is submitted only with `--yes`. In Stewardship a
form needs `--yes` when it:

- confirms a [fresh-gated](#fresh-gated-actions-from-the-command-line)
  (privileged) action;
- confirms one of the three irreversible actions: Testing cleanup, the
  Production confirmation or pre-start withdrawal;
- carries a typed value or an acknowledgement the page makes a person type
  or tick (see [typed confirmations and acknowledgements](#typed-confirmations-and-acknowledgements));
- confirms a destructive action the page asks about in its confirmation
  dialog first
  ([row actions and confirmation](../ui-conventions/spec.md#row-actions-and-confirmation)),
  such as deleting a hosted file: the shared confirmation dialog
  (`components/confirm-dialog.html`) marks the form it names
  `destructive` unless its accept is plain (a dialog that removes
  nothing), and a table row's own Delete form (`table_actions`' `post`,
  the Users page's) carries the same mark;
- applies a review that deletes or removes a schedule or reminder series,
  an email or a page's text, a report email or a campaign image
  (`destructive`);
- sends email to people outside the Admin portal, which cannot be
  recalled, from a review or dialog that asks nothing more: Email Ministry
  leaders' Apply, Sent mail's bulk Send again and Report emails' Send now
  (`destructive`; each report's own Send now form carries the mark, as its
  dialog's accept is plain);
- applies a review that says an email goes out at once (`destructive`;
  [#3772](https://github.com/epiphany40223/parishkit/issues/3772)): a
  schedule's or reminder series' whose Apply itself sends an email with a
  [send time already past](../admin-portal/spec.md#a-send-time-already-past)
  (**Apply and send**, in Testing too); a new text's on Pages and emails for
  such an email that some Family is still owed; and a report email's, or changed
  campaign dates', that leaves a report owing an email for
  [send times already passed](../report-emails/spec.md#send-times-already-passed)
  ([#3776](https://github.com/epiphany40223/parishkit/issues/3776)).
  So does **Resume** of a report email whose confirmation says the same, on a
  form of its own ([#3779](https://github.com/epiphany40223/parishkit/issues/3779)).
  An Apply whose email waits, for a pause (the report's own included), a hold,
  go-live's preparation, the
  Family links (Family mail only) or the campaign's start, needs no `--yes`,
  nor does one whose review says nothing of a send, a report email's change
  that cancels a failed email not made again included, nor the setup wizard's
  direct save in Testing.

A failed email's own Send it again, on its Mail message page, needs no
`--yes`: it is one email, and the page asks for a note, with no review and
no box to tick.

The page document marks each such form (`confirm`: `privileged`,
`irreversible`, `typed`, `acknowledgement` or `destructive`), from the
shared confirmation components that render them, and the dispatcher
refuses a marked form without `--yes` before sending anything. Today a few
privileged forms ([markers](#in-process-dispatch)) carry no mark. A test
finds a form whose template draws a required acknowledgement box and gives
it no mark; it does not see a form without a box. The seam
also enforces it where the action is taken: for an automation caller
without `--yes`, the recording call of `sign_in_instant` (the one that
records the gate's event and notice, inside the action's transaction)
refuses before anything changes, so an unmarked privileged form is still
refused. Passive checks (`record=False`, as in a preview or before
sealing a key) never refuse for a missing `--yes`. Either refusal exits 4 with
`confirmation_required` and changes nothing.

Waits for a person have no time limit, and PS-R-012 of the
[process-safety spec](../../process-safety/spec.md#limits-stopping-and-reaping)
asks that this spec say why: at a terminal, the key's paste and the
reading of what is still pasted to Ctrl-D ([secret
replacement](#secret-replacement)). They happen only when standard input is
a terminal, so an unattended run never reaches them. The wrapper reads the
key before the command opens the action's transaction, so no lock is held
while a person pastes. A limit on
reading the rest of a paste would hand the terminal back mid-paste and put
the key into the shell and its history, which that reading exists to
prevent. The person ends any of them with Ctrl-D, with Ctrl-C or by closing
the terminal (HUP), which the wrapper handles.

`--yes` states intent; it never fills in a value. The typed value or
acknowledgement is an ordinary field the caller gives (for example
Confirm Production's `typed=Production`), and the view checks it exactly as
for a person.
A reason is input, not confirmation. The structured log records
`confirmation` as `yes` on the invocation's `task_started` line for a form
that needed it; the audit trail does not record it.

`post PAGE --form ID` reads the page first, so a session whose user no
longer holds the page's capability (an Administrator who is now Staff) is
`denied` by the view's own admission before any `--yes` check and learns
nothing of the state the confirmation would describe
([#1339](https://github.com/epiphany40223/parishkit/issues/1339),
[#1341](https://github.com/epiphany40223/parishkit/issues/1341)). With
`--from`, the `--yes` check reads only the saved document, and the view
then admits as its page's post does.

### Audit attribution

The SQL context check (`stewardship_safe_context_v1`, mirrored by
`audit/schemas.py`) accepts only a closed list of context keys and no free text,
and event types must match `^[a-z][a-z0-9_]{0,63}$`. Attribution therefore
uses actors, subjects, the durable session row and correlation IDs, with no
new context keys:

- **Actor.** `actor_kind` stays `portal_user` and the actor is the approving
  Administrator, so existing logs, reports and SQL checks see that
  Administrator. The session row records who approved it (`principal_id`,
  `approving_session_id`) and when.
- **Domain records** carry the command session's `PortalSession` UUID wherever
  the page records a session; until session cleanup,
  `stewardship_automation_login` maps it to the automation session.
- **Command events.** Each `post` records one event of type
  `admin_cmd_post`, with the Administrator as actor, the **automation
  session UUID** as subject, the invocation's correlation ID, and context
  `outcome` only (`succeeded` when the page saved or showed no refusal,
  `denied` when it refused, `failed` when the outcome is unknown). The
  dispatcher records it after the view returns, in its own short
  transaction, so the page's own domain events, which share the
  correlation ID, say what was done. This is an accepted gap against the
  per-page commands, which recorded their event in the action's
  transaction: a crash between the view's commit and this event leaves
  the action without it, and the domain records' command-session UUID
  (until session cleanup) and the shared correlation ID remain the link.
  Privileged actions are unaffected, since their `automation_fresh_gate`
  event is in the action's own transaction. Because the session row is kept, this
  event identifies the channel, label and approver permanently. The
  per-page commands #2780 retired recorded their own
  `admin_cmd_<area>_<verb>` event (for example `admin_cmd_refresh_start`)
  in their action's transaction.
- **Fresh gates.** When an automation session runs a
  [fresh-gated (privileged) action](#fresh-gated-actions-from-the-command-line),
  the action records one
  `automation_fresh_gate` event (the Administrator as actor, the automation
  session as subject, context `outcome` only) and its dashboard notice
  (`fresh_gated`, or `irreversible` with the `automation_irreversible`
  incident for the Production confirmation and pre-start withdrawal), in
  the action's own transaction, so a privileged action an automation session
  ran is told apart from one a browser ran. A read, a preview or a passive
  check (`sign_in_instant(..., record=False)`) records neither. One per invocation and kind: a notice of
  the same kind for the session and the invocation's correlation ID already
  recorded suppresses a second, so an irreversible gate after a fresh-gated
  one still records its own notice and incident. Testing cleanup's gate
  (#547, in `go_live_commands.start_cleanup`) is not marked
  irreversible, so it records `fresh_gated`; its `irreversible` notice and
  incident are recorded in the cleanup's own transaction by
  `start_cleanup` itself whenever the caller is an automation session (a
  `post` of Start go-live's Apply, #2779), once a new request has begun
  (never for a replay). The retired `go-live start` command's `record`
  hook (PR 12) found that notice and recorded no second one.
- **Reads** (`get`) record exactly the view events the page records (for
  example `delivery_viewed`, `system_logs_viewed`), because the view
  records them, and no others.
- **Session events.** `automation_session_approved` (subject: the new
  session), `automation_session_ended` (subject: the session; the actor is the
  revoking Administrator or none; the reason is on the row) and
  `automation_session_refused` (subject: the session when one was identified;
  written for host mismatch, web misuse and repeated unknown secrets).

Every new event type is registered in code: types written through
`record_action` get an `audit.schemas.Action` member, direct writes get
`DIRECT_AUDIT_TYPES` entries, and each type gets a
`log_descriptions.DESCRIPTIONS` sentence, which `test_log_descriptions.py`
enforces. Contexts use the `action` context schema with only `outcome`, one
of `succeeded`, `denied` or `failed`. The retired commands' names
mapped to event types by lowercasing and replacing hyphens and spaces with
`_`, so `refresh start` became `admin_cmd_refresh_start`; those types stay
registered after #2780 so older audit events keep their descriptions. A
command that recorded no such event, such as `go-live confirm-preview`, has
no type.

The logs page shows "via automation session *label*" on every event that
carries an automation session UUID as subject or shares a correlation ID with
an `admin_cmd_*` event.

## Previews and confirmations

### Preview and confirm

Where the page shows a server-built preview and a confirm button, the
preview is a `post` of the page's preview (Review) form, and the response
offers the confirm (Apply) form with the same signed token the page
embeds, among its hidden fields. `post --from … --form` submits it, and the
view re-checks authority, versions, inventory and expiry exactly as for
the page. Tokens are bound to the portal user, not the channel.

A token is not a secret but is single-intent and expires on the page's limit,
fifteen or five minutes as the Admin portal's
[preview lifetimes](../admin-portal/spec.md#preview-lifetimes) list. An
expired or stale token is refused with
`stale_version`, and the operator previews again.

### Typed confirmations and acknowledgements

The values the page makes a person type or tick are fields the caller
gives, as the person would, and their form also needs `--yes`
([command-line confirmation](#command-line-confirmation)):

- Testing cleanup and pre-start withdrawal (whose deleted Testing data cannot
  be restored): `--yes` is the acknowledgement, since the page has no tick
  box; withdrawal also takes its `reason`;
- Production confirmation: the typed value `Production`;
- a paused live campaign's sample test email while an earlier test's outcome is
  unknown
  (`acknowledge_unknown`), a delivery's duplicate-risk resend
  (`duplicate_acknowledged`), a refused address's clearance (`verified`)
  and a bounce report (`observed`): the page's acknowledgement
  ([#3762](https://github.com/epiphany40223/parishkit/issues/3762));
- later guarded workflows (reopen, archive, return to Testing): their own
  typed values, defined when those workflows land.

### Idempotency and retries

- A keyed form (refresh, test sends, configuration requests, exports, task
  retries, delivery resolutions and resends, refusal clearances) carries
  the page's request key as a hidden field. `--request-key <uuid4>`
  replaces it with the caller's own, the one hidden field a caller may
  set; clients should pass their own key. Without one, the dispatcher
  writes the page's key to standard error before it sends the form, so it
  survives a crash, and the document repeats it. Repeating a `post` with
  the same key returns the original durable receipt, as a repeated page
  submission does.
- Token-based confirms are idempotent through the binding key.
- After exit 6 the operator reads the page or repeats with the same key or
  token; the command line never guesses that a failure means nothing
  happened.

## Shared service layer

### Caller seam

The command modules (`delivery_control_commands`, `go_live_commands`,
`confirmation_commands`, `withdrawal_commands`, `campaign_family_test` and
others) and several read helpers take an `AdminCaller`, from
`parishkit.stewardship.accounts.admin_caller`, or a Django request that
they convert to one. It is distinct from the
chrome module `accounts/admin_context.py`. Its fields:

- `session`: the Django session store, holding the recovery epoch, the
  authority fingerprint and, for automation, the marker;
- `portal_session`: the locked `PortalSession` row (the command session for
  automation), set by admission where views set `request.portal_session`;
- `principal`: the admitted principal, set by admission;
- `channel`: `web` or `automation`, set only by its constructor;
- `automation_session_id` and `scope`: the automation session and its scope;
  `None` and `full` for `web`;
- `correlation_id`: the request's or invocation's correlation ID;
- `campaign_id`: the campaign the caller targets, where there is one.

`AdminCaller.from_request(request)` is the only constructor views call. For
a web request it asserts the CSRF-processed POST under `/admin/` that
`admit_admin_action` asserts today, for state-changing calls, and on
authority rotation keeps today's behavior, including `rotate_token(request)`;
an [automatic read](../architecture/spec.md#identity-and-session-security)
that renews no activity leaves the rotation to the next request (#3991).
For a request the dispatcher built (see
[in-process dispatch](#in-process-dispatch)) it returns the automation
caller attached to it. `AdminCaller.from_automation(secret, host_digest)` is
the only command-line constructor; it performs the
[command session](#command-sessions) admission, once per invocation, and
carries whether the invocation was given `--yes`. It is called only from
Stewardship's session adapter and `admin_cli`'s session commands, which a
test enforces. It never rotates and never touches CSRF.

`principal`, `authenticated_admin`, `sign_in_instant`,
`admit_admin_action` and the domain command functions take the caller, and
every existing check stays in them. Views keep form parsing and rendering;
command modules keep every rule.

### In-process dispatch

Stewardship's session adapter (`AUTO-R-012`) gives the shared dispatcher
what it needs to run an Admin view without HTTP:

- **Resolution.** The route is resolved within the `admin:` namespace only,
  from the page name and `ARG=VALUE` arguments; a redirect is followed only
  to another `admin:` route.
- **The request.** The dispatcher builds an `HttpRequest` in the process,
  with the method, path, query, form fields and uploaded files, the web's
  configured origin as its host, the command session's Django session and
  `PortalSession`, the invocation's correlation ID, and the automation
  `AdminCaller` attached. That attachment is set only on request objects
  the dispatcher creates, never from a header, cookie or body, so no web
  request can select the automation path; and the web path's
  `authenticated_admin` refuses any session that carries the automation
  marker anyway ([refusals in both directions](#refusals-in-both-directions)).
- **Middleware.** The view runs under the web's own middleware, all of it.
  Only the CSRF check is skipped, for the dispatcher's requests alone (no
  browser and no cross-site origin exist in the process). The
  access gate and every other request-level refusal or redirect applies as
  on the web. A test fails when the web gains a middleware that nobody has
  reviewed for this (`AUTO-R-014`).
- **Streamed pages.** The reports, the Family directory and a Family's
  timeline stream their page under a campaign read guard, which on the
  web needs the server's socket so its deadline can stop the transport.
  A request the dispatcher built (by its class alone) has the dispatcher
  as its transport instead, as the
  [shared rules](../../automation/spec.md#exit-codes) say; every web
  request still needs its socket. The command session's Django session
  starts each request unmodified, as the web loads it afresh, so the
  session middleware saves only a change that request made, never inside
  a streamed page's read-only transaction.
- **CSRF exemption.** The dispatcher runs under the web's own settings
  module and marks each request object it builds as exempt, as Django's
  test client does; nothing a web request sends sets the mark. A test
  shows that a web POST without a valid token still fails the CSRF check,
  whatever header, cookie or body it carries.
- **Outcomes.** The adapter declares a convention (`AUTO-R-018`'s third
  way), which every Admin view keeps: a view redirects after a POST only
  once its change committed. So a POST that redirects is `saved`, whatever
  the page it lands on shows; one drawn in place with 200 (a preview or
  review, nothing changed) is `none`; one answered with an error status,
  or drawn in place with 200 and the in-place refusal mark that
  `web.refusals` sets on the response (`IN_PLACE`), is `refused`, or
  `invalid` when it is a 400 or carries field errors. `reason` is the
  page's closed refusal reason, else the status's (400 `invalid`, 403
  `denied`, 404 and 410 `not_available`, 409 `stale_version`); the page's
  own `stale_page` gives the code `stale_version` too (#3754). An outcome
  marker on the landed page, once the shared components carry one, wins.
- **Markers.** The shared components' attributes for the meanings
  `AUTO-R-017` lists:
  - a form without an `id`: its hidden `action` field names it;
  - the menu: the shared shell's sidebar `nav` element, on the home page,
    its groups the `nav-group` elements, each named by its heading;
  - the page's own chrome inside `main`, left out of a document's links and
    forms: the shell's `page-foot`, which holds the site footer;
  - an action unavailable without a form: the `disabled-control`
    component (its disabled control's `aria-describedby` gives the
    reason);
  - a client prerequisite: `data-missing-hint`;
  - a conditional field: `data-show-when`, on the field or an ancestor;
  - a page or region whose server-side work is running:
    `data-live-running` (#2830; see `live` under
    [output documents](#output-documents));
  - a `confirm` form: `data-pk-confirm`, which a review answer's Apply
    form (the `reviewapply` tag: `privileged` for an integration, backup
    key, System health or Update ParishSoft change, `irreversible` for
    Start go-live, Confirm Production and Cancel go-live, `destructive`
    for Stop go-live, `acknowledgement` for Sent mail's Record as not sent, Past campaigns'
    replacement of an import and a report email that sends after the
    campaign ends, `destructive` for Email Ministry leaders' Apply, Sent
    mail's bulk Send again and the reviews that delete or remove a schedule,
    an email or a page's text, a report email or a campaign image, or that
    say an email goes out at once), the
    chosen-Family test's Send, the Family directory, financial, Family
    timeline and campaign archive exports and closing or opening the
    Family portal (`privileged`), a table row's own Delete
    form (`destructive`), each report's Send now form (`destructive`) and
    the pages' own forms while they ask for a tick (`acknowledgement`;
    [typed confirmations](#typed-confirmations-and-acknowledgements))
    carry, and the shared confirmation dialog gives the form it names in
    `data-confirm-form` (`destructive`, unless its accept is plain);
    the adapter names five forms that carry none (Pause and resume mail's
    `confirm`, System health's `accept_confirm`, Held emails'
    `group-confirm`, and Restore review's `group-confirm` and
    `release-confirm`, all `privileged`;
    [command-line confirmation](#command-line-confirmation)). A privileged
    form that neither marks, such as Stop this send's, shows no `confirm`
    in the document but is still refused without `--yes`;
  - a filter form's Clear filters: `data-clear-filters`, with
    `data-filter` on a hidden field that carries a filter and `data-view`
    on a field that is a view choice;
  - a POST's outcome on the page it answers with: `data-pk-outcome`
    (`saved`), on an Apply that answers in place with 200 once its change
    committed, where the convention below would read `none`: Update
    ParishSoft's and Run again's "started" line; System health's Take a
    backup now, Turn off debug logging and Allow debug logging again
    (a hidden line in the dialog's answer), Accept this change once and
    Clear the halt (their done line); Sent mail's bulk actions (the
    hidden line the dialog's status line reads, only when the Apply
    resolved at least one email); Email Ministry leaders' Apply; Restore
    review's and Held emails' settled line, and Restore review's found
    line when it found more; and a review worklist's decision (its
    notice line, when the decision stands; issue 2780). That notice line
    is marked `refused` instead, with `data-pk-outcome-reason`
    (`stale_version`), when someone else changed the item first and the
    decision was not recorded: the post exits 1 and, as for every refusal
    under `--out`, writes no file; its summary gives the reason and that
    code's message, never the line's own words, which can name a person
    (`AUTO-R-013`; issue 3836).
    Import Ministry leaders' Apply redirects, so it needs none. A repeated
    Apply that returns the first one's receipt is marked too, as a
    repeat returns the first receipt (`AUTO-R-011`): `saved` says the
    change stands, not that this request committed it. Like every marker it is read from a page the document may
    print, so these personal-data routes' Apply is posted with `--out`;
    without it the outcome reads `none`;
  - a value to read or copy that is not a field: an `<output name>`
    element (the Backup encryption key change's challenge), listed in
    `outputs`;
  - notice levels: the existing notice classes
    ([shared visual style](../ui-conventions/spec.md#shared-visual-style),
    Notices), mapped as
    `notice-error` and `notice-danger` to `error`, `notice-warning` to
    `warning`, `notice-success` to `success`, `notice-info` to `info` and a
    plain `notice` with none of them to `warning`, its default kind, besides
    `role="alert"` and `role="status"`; a level class wins over the plain
    `notice` it sits beside, and a notice class over the element's role;
  - the error summary: `data-error-summary` on the `notice notice-error`
    section that the base template draws from
    `components/errors.html`, whose links point at the fields.

  The kind of unavailability (`server` or `temporary`) and column ids
  have no marker yet.
- **The response.** The dispatcher follows redirects, gives a `file`
  route's bytes to the [download](#uploads-and-downloads) path, and hands
  every rendered page to the shared extractor.
- **Product marks.** The adapter names the [excluded pages](#excluded-pages),
  the pages that show Family-level personal data, and how `pages` finds
  each page's purpose and role.

The retired per-page commands called the services below their views
through request-free functions that earlier pull requests extracted
(recorded in the
[ADM-11 checklist](../../../tasks/stewardship/admin-portal.md#adm-11-admin-automation-interface)).
Those functions stay where the views use them; #2780 removed only what the
commands alone used, such as their read models, the export requests no
page makes and their own refusal details.

## Personal data on the command line

Command output can end up in terminal scrollback and an assistant's context.
This limits accidents; it does not hide data from the host operator (see
[threat model](#threat-model)).

- `AUTO-R-013` applies. A page that shows Family-level personal data
  (Family names, contact details and codes, directories, financial detail,
  information and Ministry follow-up items, delivery recipients, the
  Testing Families list, the names behind chosen-Family test DUIDs, a
  Family's hub and timeline) is marked in the adapter, and `get` or `post`
  writes its document only to an owner-only file with `--out`, from a
  full-scope session, exactly as a [download](#uploads-and-downloads) is
  written. Standard output then carries only the path, size and digest.
  A `get` without `--out` is a usage error (exit 2) and reads nothing; a
  `post` whose redirect lands on a marked page without `--out` prints the
  outcome only, with the landed page's name and nothing from the page; a
  read-only session is refused (`denied`). Every `admin:` route's registry
  entry declares `personal_data` true or false, with no default: a page
  added later sets its own, and the guard
  test fails on a route with none and on any test-data Family's name,
  email or code in an unmarked page's document. This replaces the per-page
  commands' field allowlist test.
- Other pages print to standard output: status and progress, counts,
  states, identifiers and the settings the pages show.
- The file records the same audit event as opening the page or downloading
  the file does. Nothing deletes it: `pk-admin exports clean` leaves
  `--out` files ([uploads and downloads](#uploads-and-downloads)), and the
  operator guide asks that they be deleted once used, as for every report
  export.
- Chosen-Family tests take ParishSoft Family DUIDs; the page's preview
  lists the DUIDs with their eligibility, and the names behind them are a
  marked page or export.

## Excluded pages

The dispatcher refuses these `admin:` routes as a usage error (`excluded`,
exit 2), each for the reason given, and `pages` lists them with that
reason (`AUTO-R-002`):

- **The first-Admin setup wizard** (`setup`, `setup_finishing`,
  `setup_source`, `setup_branding`, `setup_branding_asset`,
  `setup_credential`, `setup_confirmation`, `setup_mail`,
  `setup_mail_status`, `setup_notification`, `setup_notification_status`
  and `setup_step`): a one-time, browser-led flow that stages credentials
  and uploads, with `pk-stewardship bootstrap` as its offline counterpart
  (see
  [bootstrap and first-Admin wizard](../admin-portal/spec.md#bootstrap-and-first-admin-wizard)).
  As defense in depth, `setup_credentials` refuses an automation caller.
- **Browser sign-in and session chrome** (`login`, `logout`,
  `session_status`, `session_renew` and `signed_in_sessions`): the session
  commands cover the automation side, and the operator's offline recovery
  signs everyone out.
- **Revoking sessions and acknowledging automation notices**
  (`automation_sessions` and `automation_notices`): the human side of the
  interface, browser-only as before, so a session cannot end the other
  sessions or acknowledge the notices that report it. Automation access
  itself (`automation_access`) is readable; its Approve form is the
  approval page's and is refused below.
- **The approval page** (`automation_approval`): approval needs a
  Google-signed-in browser, and its SQL guard refuses a command session
  anyway ([pairing](#pairing)).
- **Each page's form without its trailing slash** (#525, every
  `…_slashless` name in `admin_urls/slashless.py`), which only redirects to
  its page.
- **Any route that answers with a secret or token** (`AUTO-R-019`), with
  no exception (the Administrator's decision of 2026-12-06 in the
  top-level [decided points](../../automation/spec.md#decided-points)):
  automation never retrieves a secret. #2779 found one: Open form's
  hand-off (`family_open_form`, #529), a browser-only action whose answer
  is a one-use secret that the browser redeems to open the Family form.
  Every read of it and post to it is refused, so the Open form buttons of
  the Family directory and a Family's timeline cannot be used from the
  command line, and `pages` lists it as returning a secret or token. A
  route that ever does so is named here too.

Reopen, archive and return to Testing have no pages yet;
each workflow's own specification decides whether its final confirmation
is excluded. Update ParishSoft's final confirmation is not excluded
([#1755](https://github.com/epiphany40223/parishkit/issues/1755)). Pages
the retired commands left web-only (held-email decisions, the Campaign
setup stepper's progress) are reachable like any other page. The Restore
review page (`maintenance`), which holds the restore's release, is not
excluded either, but no session can reach it after a restore
([session rules](#session-rules)).

## Existing operator commands

These stay as they are and are not wrapped by `pk-stewardship admin`. They act
as the host operator (`actor_kind` `operator`), not as a portal user:

- diagnostics: `health`, `load-check`, `source-form-check`, `healthcheck`,
  `installer-healthcheck`, `upgrade-check`, `schema-fingerprint` (see the
  [schema guide](../../../guides/stewardship-schema.md#the-fingerprint-of-a-live-database)),
  and the database connection
  source checks `database-sources` and `hba-check` (see
  [database connection sources](../operations/spec.md#database-connection-sources));
- the server's own notice that an update failed, which its updater starts:
  `update-notice` (see [`notify`](../../host-tooling/spec.md#stewardship));
- one-off data repair: `engagement-backfill`;
- lifecycle: `bootstrap`, `migrate`, `database-roles`, `database-grants`,
  `provision-runtime`, `retarget-image`, `acknowledge-credential`,
  `config-check`, `validate-deployment`, `confirm-deployment`,
  `collect-static`;
- recovery: `preview-admin-recovery`, `recover-admin` (see
  [offline Admin-access recovery](../operations/spec.md#offline-admin-access-recovery));
  a recovery also ends every automation session approved before it;
- users upgrade: `upgrade-users` (see
  [users upgrade from sign-in rules](../operations/spec.md#users-upgrade-from-sign-in-rules));
- report emails upgrade: `upgrade-reports`, the one offline conversion of
  the daily and weekly digests;
- processes the deployment starts: `service` and `runtime`;
- checking a past campaign's workbook without a session: `archive-check`;
- restore: `restore-check`, `restore-compare` and `restore-begin` (see
  [restore](../operations/spec.md#restore));
- automation: `revoke-automation-sessions` (see [session rules](#session-rules)),
  run in every restore and available to end every session at once;
- backup: `backup` (including the request mode that
  [System health](../admin-portal/spec.md#take-a-backup-now) adds),
  `backup-open` and `backup-key-check` (the key pair is made and proved
  with `openssl`, not the image; `backup-keygen` and `backup-prove` are
  removed, see the operations specification's
  [Backup encryption key](../operations/spec.md#backup-encryption-key)),
  the off-site copy, `upload`, and the upgrade's two checks for them:
  `uploader-password-check` (the uploader's password against a stored
  verifier) and `egress-probe` (the backup profile has no route out);
- debug logging: `debug-off-clear`, which clears the System health
  [debug-off switch](../admin-portal/spec.md#turn-off-debug-logging)
  (ADM-13), run offline from the admin-recovery profile; it records
  `debug_logging_allowed` with `actor_kind` `operator`, naming the cleared
  switch, in the clear's transaction;
- smoke tests: `smoke` (its `parishsoft` check is the installer's own
  classification: `valid` for a key that reaches the configured
  organization, even when it reaches others too, and `mismatch` for one that
  does not, [#1554](https://github.com/epiphany40223/parishkit/issues/1554));
- LOCAL and development only: `prepare-development`, `local-sign-in`,
  `local-seed`, `local-spike`, `local-spike-report`,
  `local-rehearsal-report`, `fake-parishsoft`.

Operator commands are host maintenance that the portal cannot express.
`pk-stewardship admin` commands are portal actions and are attributed to a
portal user. The operator commands, the operator scripts under
`tools/stewardship-ops/` (including the upgrade and backup tools) and the
host wrapper's own verbs (`exports clean`) are host-level tools: they are
outside the top-level [admin automation rules](../../automation/spec.md#scope-and-precedence)
and are not twins.

## Schema impact

The first design needed no schema change: its sessions were ordinary Admin
sessions bounded by the approving browser session's 12-hour lifetime. The
decisions of October 4 make durable records necessary:

- a session must outlive deploys, restarts and its approving browser session
  for up to 30 days, while `stewardship_portal_session` rows are capped at 12
  hours by their insert guard, idle out after 60 minutes, and are deleted by
  session cleanup;
- four SQL guards must tell an approved, full-scope, still-authorized
  automation session from a browser session, which Django's signed session
  data cannot show to SQL;
- the portal must list sessions with last use and end reasons, the audit
  trail must keep the label and approver after the session ends, and notices
  need a store that the existing security-event and incident records cannot
  provide.

Extending `stewardship_portal_session` instead (a kind column and a 30-day
cap) was rejected: it would relax the 12-hour insert guard for every session
and require every one of the many 60-minute activity checks in the schema to
special-case automation, a far wider change than new tables and six amended
guards. Valkey is not a durable credential store.

The changes, each a forward migration under the
[post-launch schema policy](../operations/spec.md#post-launch-schema-policy)
with one frozen SQL file taking the next unused repository-wide prefix at merge
time:

1. **Automation sessions and notices (PR 2).** A new `accounts` migration and
   frozen file (for example `0004_automation_sessions.sql`).
   - **New objects**, with plain `CREATE`, living only in the frozen file:
     `stewardship_automation_session`, `stewardship_automation_login`,
     `stewardship_automation_notice` and `stewardship_automation_notice_ack`,
     with their constraints, indexes and guard triggers;
     `stewardship_automation_fresh_v1`; `stewardship_automation_live_v1`,
     the one definition of [liveness](#session-records) that the guards,
     `stewardship_automation_fresh_v1` and Python's listings and checks all
     read; `stewardship_portal_session_cleanup_guard_v1`, a trigger on
     `stewardship_portal_session` that lets the worker end or delete only an
     Admin session that has already ended; and
     `stewardship_admin_session_purge_v1(uuid[])`, a `SECURITY
     DEFINER` function, revoked from `PUBLIC` and granted to the worker
     through `runtime_functions`, that deletes the Django sessions of the
     named Admin session rows that have already ended, so the
     [maintenance task](#maintenance-task) never reads a session key.
   - **Altered baseline objects**, each given its final definition in the
     baseline file and re-created in the frozen file, copied verbatim:
     the `ops_incident_kind` constraint on `stewardship_ops_incident`
     (dropped and re-added with the four automation kinds;
     `operational_incidents.sql`); `stewardship_ops_incident_state_v1`, so the
     web login may observe those kinds (`operational_incidents.sql`);
     `stewardship_ops_content_v1`, with their fixed titles and instructions
     (`operational_render.sql`); and `stewardship_task_type_login_v1`, mapping
     `automation_maintenance` to `pk_stewardship_worker` (`functions.sql`).
     PR 2 first checks every other function that lists incident kinds or task
     types and adds any it finds to this list.
   - **Django model state.** `ops_incident_kind` is generated from
     `IncidentKind` in `jobs/operational_models.py` (Django state in
     `stewardship_jobs` migration 0002), and CI runs `makemigrations --check`.
     So PR 2 also adds a `stewardship_jobs` migration, depending on the
     `accounts` one, with only the state operations for the changed
     constraint (`SeparateDatabaseAndState`, no SQL), while the frozen file
     changes the database.
   - The `DO` block raises unless each new object exists and each altered
     function body and the constraint contain the new values.
   - The **session guard** enforces the [pairing](#pairing) rules on insert:
     web login only; a live approving browser session of the principal that
     is not a command session (signed in within five minutes until migration
     0114 removed the age check, #1547); the
     principal an Administrator; `expires_at` after `statement_timestamp()`
     and at most 30 days after it; scope and digest formats. On update it
     admits only `last_used_at` forward to at most now (web), and `revoked_at`
     and `end_reason` once and together with a version advance: any reason
     from the web, `role_lost`, `user_removed` or `recovery` from the worker,
     and `restore` or `revoked_by_operator` from the admin-recovery login. It
     refuses deletes.
   - The **login guard** admits an insert only when the command session was
     created in the same transaction (`created_at` at or after
     `transaction_timestamp()`), after the automation session was created, is
     not the approving session, belongs to the principal, has the automation
     session's `authenticated_at`, and ends no later than it, and the
     automation session is live. It refuses updates, and admits a delete only
     when the command session row no longer exists.
   - The **notice guards** make notices insert-only and admit an
     acknowledgement only by a current Administrator for themselves.
   - **Grants**, through the database grant manifest and each login's grant
     tests: the web login gets `SELECT` and `INSERT` on the session table and
     column-level `UPDATE` on `last_used_at`, `revoked_at`, `end_reason`,
     `version`, `updated_at`, `actor_id` and `correlation_id`; `SELECT` and
     `INSERT` on the login table; `SELECT` and `INSERT` on the notice and
     acknowledgement tables; and the incident privileges its new kinds need.
     The worker and admin-recovery logins get the grants listed under the
     [maintenance task](#maintenance-task) and [session rules](#session-rules).
     Every table joins the schema inventory, as
     `stewardship_family_engagement` did.
   - **Code registries** in the same PR: the task type in the worker's
     compiled registry (`runtime_background.py`), its scheduler producer, and
     the four incident kinds with their CRITICAL level in `IncidentKind` and
     the operational incident registry, and in the kinds list of the
     [operational alerts guide](../../../guides/stewardship-operational-alerts.md).
2. **Fresh-gate acceptance (PR 5a).** A second migration,
   `stewardship_accounts.0005_automation_fresh_guards`, and frozen file
   `0013_automation_fresh_guards.sql` that creates
   `stewardship_automation_fresh_principal_v1` (plain `CREATE`,
   migration-owned, `SECURITY DEFINER` with a fixed `search_path`, revoked from
   `PUBLIC`; `EXECUTE` for the web and the three installer logins comes from
   `runtime_functions` in the `database-grants` step, and
   `admit_installer_database` allowlists it) and re-creates with `CREATE OR
   REPLACE`, copied verbatim from the edited baseline files, the [four
   session-bound guards](#sql-guards-that-accept-automation-sessions)
   (`delivery_control.sql`, `family_mail_tests.sql`,
   `production_confirmation.sql`, `production_withdrawal.sql`) and the two
   [secret request guards](#secret-replacement)
   (`stewardship_sealed_intake_admission_v1` and `stewardship_secret_state_v2`,
   in `functions.sql`), and ends with a `DO` block that raises unless the new
   function exists and each installed body contains the automation clause. The
   function-equality test checks each copy against the baseline, and the
   upgrade-parity test checks the catalog. The Production confirmation's
   post-cleanup clause still requires cleanup's `complete` event; an
   automation session only replaces the sign-in after it (migration 0114
   later dropped the sign-in-after-cleanup and five-minute clauses; the
   session-bound guards still call `stewardship_automation_fresh_v1` for a
   command session, and the secret request guards called 0114's
   `stewardship_automation_instant_ended_v1` instead of the principal
   helper, until 0125 bound a request to its named automation session).
   Admission
   (`admit_admin_action`) refuses an automation caller for
   `DESTRUCTIVE_CONFIRMATION`, which no workflow uses yet. As the
   [secret replacement](#secret-replacement) rules accept, the two secret
   request guards bind the principal and the recorded sign-in instant, not
   a session row: any live full-scope session of that Administrator with
   that instant admits the request (until frozen migration 0125, #1763,
   bound a request to the automation session it names). The secret guards
   call the function
   only for the logins granted it (the web or the schema owner at intake;
   the parishsoft, google_workspace and slack installers at testing), so
   any other login keeps its plain refusal (since 0125, any other login
   that names a session is refused). `sign_in_instant` refuses an
   automation caller outside a transaction, since the row lock must last
   until the action commits. Telling an automation action apart in the
   audit trail (its `admin_cmd_*` event and the fresh-gated notice) comes
   with PR 5b and the commands.

Audit adds event types only, which match the existing event-type constraint,
with contexts limited to `outcome`, which `stewardship_safe_context_v1`
already accepts. No applied migration changes, and no baseline table gains or
loses a column; the baseline changes are the one constraint and the nine
functions named above. Any further schema need found during implementation
amends this specification first. Two later features did, each with its own
forward migration specified where the feature is:
`0037_family_test_names.sql` for the chosen-Family test names export
([#817](https://github.com/epiphany40223/parishkit/issues/817)), widened to every file format by
`0049_family_test_names_formats.sql`
([#966](https://github.com/epiphany40223/parishkit/issues/966)), and
`0038_admin_command_failure_log.sql` for the
[durable failure entry](#durable-failure-entry)
([#617](https://github.com/epiphany40223/parishkit/issues/617)).

## Testing requirements

Normal CI uses no real ParishSoft, Google, mail or Slack credentials. Tests
MUST prove:

- **pairing:** the full `login start` and `login wait` round trip; `start`
  prints its pending document at once; `wait` can be repeated while pending;
  expiry clean-up (`pairing_abandoned`); single use; a wrong code refused
  without identifying any record; approval needs the Administrator role and
  a live Admin session of any sign-in age, refused for Staff and Ministry leaders, from a command
  session and for a mismatched expected email; the approver can lower but not
  raise the scope and lifetime; the SQL guard refuses a direct insert that
  breaks any pairing rule; the approving session unchanged; the secret never
  printed, logged or stored, only its digest;
- **wrapper and session file:** run against a fake `docker`: creation with
  mode 0600 in a 0700 directory and exclusive create; refusal of wider modes,
  another owner, malformed or oversize content and names outside
  `[a-z0-9-]{1,32}`; session selection by `--session`, `PK_ADMIN_SESSION` and
  the single-file default; the HMAC host digest and exit 2 without
  `/etc/machine-id`; the preamble read exactly once; standard input forwarded
  only for a `-` input; an upload read once from a regular file within the
  page's limit; `--out` with digest check, no overwrite and refusal to
  stream to a terminal;
- **lifecycle:** a session works across a container restart (new process, same
  file); it ends at `expires_at`; the 72-hour warning; revocation by owner, by
  another Administrator and by `logout` takes effect at the next command and
  records the revoking Administrator; loss of the Administrator role,
  deleting the user and an offline recovery each end it before any further
  command and in SQL, and listings show it ended at once;
  `revoke-automation-sessions` on the admin-recovery login revokes every live
  session (`restore`, `revoked_by_operator`) and nothing else; a host-digest
  mismatch refuses and revokes; a
  role or Ministry change that keeps Administrator ends only the running
  command session; the approving browser session's sign-out or timeout does
  not end it;
- **command sessions:** one per invocation, linked, with the automation
  session's `authenticated_at` and a deadline within four hours and the
  automation deadline; the login guard refuses a link to a session from
  another transaction, an older session, or the approving session; ended at
  exit without an audit event; a long watch keeps it active; cleanup removes
  it and then its link row, and the guard refuses any other delete;
- **refusals:** `authenticated_admin` on the web path, including the
  `AUTH_ROUTES` session views and `/admin/logout`, refuses a command session's
  key and revokes its automation session as `misused`; the command line
  refuses every profile and SQL login other than the admitted web, and a
  signing receipt that differs from the running web's; repeated unknown
  secrets from one host digest are each refused at once (decision 12) and
  create one notice per host digest per hour, while a valid session's
  command (a pause included) is never refused by them;
- **session directory:** no rendered Compose service mounts
  `run/admin-automation`, the backup's archived trees exclude it, and generic
  run cleanup skips it;
- **maintenance task:** it deletes ended Admin session rows and then orphaned
  link rows, records `role_lost`, `user_removed` and `recovery` endings with
  their notices, resolves quiet automation incidents, and the session guard
  refuses any other ending from the worker;
- **fresh gates:** `sign_in_instant` admits a full-scope, live automation
  caller at each listed call site, recording its event and notice, and
  refuses a read-only or no-longer-live session (`denied`); each guard that
  migration 0114 replaced, run against its old and its new definition,
  admits a session whose sign-in is older than five minutes only under the
  new, still refuses revoked, expired, idle and other actors' sessions, and
  admits a command session; the frozen file's `DO` block fails against an
  unchanged guard;
- **confirmation:** each kind of form that needs `--yes` (privileged,
  irreversible, typed, acknowledgement, destructive) changes nothing
  without it (exit 4), and acts with `--yes` and the right typed value; a
  privileged form the document did not mark is still refused by
  `sign_in_instant`; `--yes` never fills a typed value; the structured log
  records `yes`;
- **secret replacement:** the wrapper refuses a secret argument, a file with
  group or other permissions or another owner (checked on the open
  descriptor, so a file swapped after opening is not read), the retired
  commands' key options, a secret
  field given as `FIELD=VALUE` or `FIELD=@PATH`, and an oversize value, and the command
  refuses an oversize decoded value; terminal input restores echo on every
  exit path (QUIT included, exit 131) and accepts multi-line JSON ending
  with Ctrl-D; a key pasted at a terminal only after the command ended is
  neither shown, run nor kept in an interactive shell's history, and a
  command is refused without pgrep; a run with a key has a core size limit
  of 0; the base64 line leaves the prompt input intact; normalization matches
  `InlineCredentialForm` per target; a FIFO or other non-regular path is
  refused before it is opened; a value with NUL or empty after normalization
  is refused; the public key and proof code reach the container on their own
  tagged lines; `setup_credentials` refuses an automation caller; the web and
  each installer login pass admission after `database-grants` with the new
  definer function from `runtime_functions` and fail it with any other
  definer routine; the function returns false, never NULL, for a missing,
  read-only, revoked or expired session; a session revoked between
  submission and the installer test leaves the request to expire with the old
  key installed, shown as expired; the value never appears in
  output, logs, exceptions or audit; key replacement, finish switching and
  the backup key change produce the same requests, security event and audit
  as the page; the two secret request guards admit a full-scope automation
  request under their new definitions and refuse it under their old ones,
  and still refuse a read-only, revoked or expired session;
- **notices:** each event in the [table](#notifications) creates its dashboard
  notice and, where stated, observes its incident kind, whose fixed content
  renders through `stewardship_ops_content_v2` in the opened, repeated and
  resolved phases; a burst opens one episode, and its resolution an hour later
  sends the resolved text; acknowledgement affects only the acknowledging
  Administrator; labels are escaped on the dashboard; no secret, digest, label
  or Family data appears in email or Slack;
- **seam and dispatch:** `AdminCaller.from_automation` is referenced only
  from the session adapter and `admin_cli`'s session commands; a read-only
  automation caller is refused by `authenticated_admin(activity=True)`,
  `admit_admin_action` and `sign_in_instant` directly, without the
  dispatcher; a web request cannot carry an automation caller; only
  `admin:` routes resolve and redirects never leave them; every
  [excluded page](#excluded-pages) is refused; the middleware list test of
  [in-process dispatch](#in-process-dispatch);
- **generic interface:** PostgreSQL tests drive real flows end to end, as
  #2779 lists: a read, a save, a preview then confirm through `--from …
  --form`, a wizard step, an upload, a download, a refusal, a read-only
  session refused; each `post` records the page's own domain events plus
  one `admin_cmd_post` event; view state carries across two invocations of
  one session and not to another session;
- **extraction:** extractor unit tests over fixed HTML; the guard test
  that every non-excluded `admin:` page renders in the test data and
  extracts cleanly (`AUTO-R-008`); golden page documents for a few fixed
  pages;
- **audit registration:** every new event type has its `Action` or
  `DIRECT_AUDIT_TYPES` entry and a description sentence;
- **previews:** a token confirms once; an expired, altered, other-user or
  stale-inventory token is refused with nothing changed; a repeated confirm
  returns the original record;
- **scopes:** read-only sessions are refused every state-changing,
  fresh-gated and export action: every `post` but the named passive-read
  forms, and every download, by the dispatcher before sending; again in
  Python by the seam; and, for the six changed guards and each ADM-13
  action guard, in SQL; every personal-data page is refused too;
- **output:** no credential, secret field value, CSRF token or exception
  text in any document, and none of the seeded secrets or the session's
  key in any output mode (`data`, errors, `--html`, `--text`) or log
  (`AUTO-R-019`); every `admin:` route declares `personal_data`, and
  no test-data Family's name, email or code appears in an unmarked page's
  document; a personal-data page without `--out` is refused and reads
  nothing, and a `post` landing on one prints the outcome only; the
  response-to-exit mapping (including the uncaught-exception classes) in its stated order; a
  generated request key is on standard error before the form is sent;
- **downloads:** the streamed bytes match the response's size and digest;
  audit parity with the page download;
- **migrations:** the frozen-file digest pins, the function-equality check and
  upgrade parity from the previous release tag.

PostgreSQL-backed tests use the existing disposable database fixtures. Before
the first Production use, a documented human run in the
[local environment](../local-environment/spec.md) exercises pairing, a
container restart with the session kept, a schedule change, a refresh, a
chosen-Family test, a pause and resume with and without `--yes`, an export
download, revocation from the portal, and the notices, through `get` and
`post`.

## Delivery plan

Each pull request has its own independent review and full CI, and none is
deployed to Production without the Administrator's approval of that
deploy.

**Built, October to December 2026.** ADM-11's PR 0 to PR 12 built this
specification, the `AdminCaller` seam (PR 1), the automation sessions,
pairing, host wrapper, session file, notices and maintenance task (PR 2,
with the first migration), fresh-gate acceptance and `--yes` (PR 5, with
the second migration), secret replacement through the wrapper (PR 10) and
the per-page commands, PR by PR, in the order the live campaign needed
them. The
[ADM-11 checklist](../../../tasks/stewardship/admin-portal.md#adm-11-admin-automation-interface)
records each landed part and its evidence. The per-page commands still
unbuilt when the Administrator decided on December 6, 2026 (the rest of
PR 8, PR 10 and PR 11) are retired, not built.

**Generic interface and retirement, from December 6, 2026**
([#2777](https://github.com/epiphany40223/parishkit/issues/2777)):

1. **Specification** ([#2778](https://github.com/epiphany40223/parishkit/issues/2778)),
   docs only: the top-level [admin automation spec](../../automation/spec.md)
   and this rewrite, for the Administrator's review before any code
   changes.
2. **`pages`, `get`, `post` and `help`**
   ([#2779](https://github.com/epiphany40223/parishkit/issues/2779)): the
   shared dispatcher, extractor and discovery in `src/parishkit` with
   Stewardship's session adapter, Django session reuse, the page document,
   `--from … --form`, `--yes`, uploads, downloads, `--request-key` and
   `--watch`, the extraction guard test, the wrapper's updates and a short
   operator guide section; it deletes `admin_parity.py` and
   `test_admin_route_parity.py`. Needs this specification approved.
3. **Retire the per-page commands**
   ([#2780](https://github.com/epiphany40223/parishkit/issues/2780)): an
   inventory of every command and every caller outside the command line
   (tools, scripts, runbooks, release and deploy kits, cron, tests, the
   operator guide), each caller moved to `get` or `post` in the pull
   request that removes its command; then the commands, their read models,
   the catalog and their tests and guide sections, in a few deletion pull
   requests by area. It keeps the automation sessions, pairing, the
   session file, revocation, audit attribution, the `AdminCaller` seam,
   process admission and logging. Needs #2779 merged first, so nothing
   loses its command-line path. Scheduled now, not after the second
   parish's campaign (decision 21).

## Decisions

Decided by the Administrator on October 4, 2026, on #463: what was proposed,
what was decided, and why. Items 12 to 15 were decided later that day, on the
Administrator's reasoning that the command line runs only on the deployment
host, so anyone able to use it has already wholly compromised the system, and
items 16 to 19 last, closing every open question. Items 20 to 22 were
decided on December 6, 2026, on #2777.

1. **Interface.** Proposed and decided: host command line only; HTTP API
   rejected; MCP deferred. Because a public API contradicts the architecture
   and widens the public surface.
2. **Identity.** Proposed and decided: sessions delegated by a named
   Administrator in the browser, instead of the issue's installer-provisioned
   credentials. Because the role model, Google sign-in at approval,
   revocation and attribution carry over with no new identity rules.
3. **Scopes.** Proposed and decided: read-only and full. Because finer scopes
   have no need yet.
4. **Who may pair.** Proposed: any portal user, limited by their own roles.
   Decided: Administrators only. Because the interface is for
   whole-deployment automation.
5. **Fresh-gated actions.** Proposed: a browser approval of the exact action
   for Testing cleanup, the Production confirmation and withdrawal, and a
   five-minute browser step-up for the others. Decided: no browser step-up and
   no per-action approval; a prompt that `--yes` skips. Because the command
   line is for agents and larger-scale automation that must run unattended.
6. **Emergency pause.** Proposed: keep its fresh sign-in. Decided, after a
   follow-up question: no step-up, as in 5. Because a pause should not wait for
   a person either.
7. **Secret replacement.** Proposed and decided: browser-only for now.
   Because no automation need exists yet. Reversed later on October 4, 2026
   by decision 15.
8. **Family-level personal data.** Proposed and decided: only in owner-only
   export files from a full-scope session. Because terminal output reaches
   scrollback and assistants' context.
9. **Session lifetime.** Proposed: bounded by the approving browser session's
   12-hour lifetime and ended by its sign-out. Decided: independent, up to 30
   days, revocable, ended on role loss or removal, the same for both scopes.
   Because automation must outlive one browser session; this reverses the
   earlier rejection of a durable session table (see
   [schema impact](#schema-impact)).
10. **Order.** Proposed and decided: live-campaign commands first, go-live and
    withdrawal last. Because go-live matters again only for the next
    campaign.
11. **Session file.** Proposed: the web container's `/tmp`. Decided: an
    owner-only file on the host, passed in. Because sessions must survive
    deploys and restarts; it is passed on standard input rather than mounted.
12. **Rate limits.** Proposed: per-session limits on state-changing and
    fresh-gated commands, and a limit on unknown-secret lookups. Decided: no
    rate limits. Because they would hinder the Administrator more than an
    intruder. Review then applied the same rationale to the approval page's
    user-code attempt limit and dropped it, since a correct guess can only
    approve a pairing that expects the guesser's own email.
13. **High-impact changes.** Proposed: browser-only from a session. Decided:
    allowed from a full-scope session with the portal's authorization and
    audit. Because a host intruder could make them anyway.
14. **Notices and audit.** Proposed and decided: kept. Because they inform
    without restricting.
15. **Secret replacement (reverses 7).** Proposed (decision 7):
    browser-only. Decided: allowed from the command
    line, read from a file or standard input, never an argument, never echoed
    or logged, with the portal's validation, confirmation and audit. Because
    host access already exposes the installed credentials.
16. **Approval-page scope and lifetime.** Proposed and decided: pre-filled from
    the request, lowerable, never raisable. Because the operator states what
    the task needs and the approver can only narrow it.
17. **Notification channels.** Proposed and decided: a dashboard notice for
    every event; email and Slack for approval, refused use, user, role and
    rule changes, key and notification changes, and the three irreversible
    actions; routine fresh-gated actions dashboard-only. Because Slack-only
    delivery would need a route split in operational dispatch, and routine
    actions would otherwise flood email.
18. **Host binding.** Proposed and decided: accepted, including that a host
    rebuild ends every session, with exit 2 when `/etc/machine-id` is
    missing. Because pairing again is cheap and the binding catches a copied
    file.
19. **Role grants and fresh sign-in (#383).** Proposed: options (a) keep the
    portal's low-friction role changes, (b) require a fresh sign-in for
    high-impact expansions, or (c) for any role addition. Decided: (a), and
    sessions follow the portal. Because role maintenance should stay low
    friction, with the security event and email as the detective control.
20. **Generic interface, no twins.** Proposed (#2777, after the
    simplification report on
    [#143](https://github.com/epiphany40223/parishkit/issues/143)): replace
    the per-page commands with `pages`, `get`, `post` and `help` over the
    real views, a generic page document and progressive disclosure.
    Decided: yes; no new twin is written, typed confirmations and
    acknowledgements are fields that need `--yes`, and the sessions, scopes,
    notices, audit and `AdminCaller` seam stay. Because the twins cost
    about 34,000 lines in 49 modules and about 1,400 tests in 146 files
    (about 9% of the suite and of CI time), plus a parity ledger, for every
    new page, forever, while adding no rule the page did not already hold.
21. **Retire the twins now.** Proposed: deprecate the existing commands and
    remove them after the second parish's campaign. Decided: remove them now
    (#2780), once #2779 gives every action its generic path. Because it
    cuts CI time and the code to maintain at once.
22. **ParishKit-wide.** Decided: the rule holds for every product, Sync
    included, in a top-level spec, with the generic parts shared in
    `src/parishkit` and a session adapter per product. Because Sync has no
    twins today and must not grow any.

## Non-goals and rejected alternatives

- **Browser automation of the UI:** fragile against label changes (see #462),
  unable to carry a Google sign-in, and slower; kept only as a fallback.
- **Keep writing twins** (rejected on December 6, 2026): the cost in
  decision 20, for every new page, forever.
- **Per-view JSON contexts** (serializing each view's template context,
  rejected on December 6, 2026): it leaks internal names and model objects,
  needs work per view, and is not a stable contract; the page document is
  extracted from what the page shows instead.
- **Direct SQL writes:** bypass application validation and the audit trail.
- **A request-faking adapter** that builds a fake `HttpRequest` with CSRF
  marked as done, so commands call views unchanged: rejected on October 4,
  2026 as a back door shaped like the front door, and superseded by
  decision 20. The [in-process dispatch](#in-process-dispatch) does build
  its own request, but the channel stays explicit: the request carries an
  automation `AdminCaller` made from the automation session, only request
  objects the dispatcher creates are exempt from CSRF, no web request can
  select that path, and the web path refuses automation sessions.
- **A CLI that calls the web over loopback HTTP:** needs cookie and CSRF
  handling and host and origin checks for an internal caller, and puts a
  network hop between the command and the view, for no gain over running
  the view in process.
- **An operator-identity command line** (`actor_kind` `operator`, no portal
  user): it would bypass the role model and attribute actions to nobody.
- **Installer-provisioned automation tokens:** the credential installer
  pattern suggested in the issue, still rejected. Such a token is provisioned
  by host access alone, approved by no person, never expires, is tied to no
  one's role and is rotated only by reinstalling. An automation session
  differs on each point: an Administrator approves it from a Google-signed-in
  browser session; it expires within 30 days; it is listed and revocable in the
  portal and ends when that Administrator loses the role; it acts as, and is
  attributed to, exactly one Administrator; and only its digest is stored.
- **Per-action browser approval and step-up** (the first design): rejected by
  the Administrator on October 4, 2026, because it defeats unattended
  automation.
- **Extending `stewardship_portal_session` to 30 days:** see
  [schema impact](#schema-impact).
- **Reusing the security-event record for notices:** it is tied to
  configuration activations and role rules.
- **A new mail purpose for automation email:** it could carry the label and
  reach a just-removed Administrator, but would duplicate the operational
  path's outbox guard, cohort and recipient bindings, prepare and dispatch
  checks and content function; new fixed-text incident kinds reuse them.
- **Mounting the session directory into the web container:** exposes every
  session to the long-running web process, and changing mounts recreates the
  web container. Standard input passes one session to one command.
- **Writing exports inside the container:** its `/tmp` is a `tmpfs` that
  `docker compose cp` cannot read; the wrapper streams them to the host
  instead.
- **A separate one-shot command-line container** with its own mounts: it would
  duplicate the web's credential and lifecycle mounts for no gain over
  `docker compose exec`.
- **Storing the secret, or a reversible form of it, in the database:** a dump
  or backup would then yield working sessions; a SHA-256 digest of a 256-bit
  random secret is enough, with no need for a slow hash.
- **Free-text audit context:** would need a context-check change; the
  durable session row carries the label instead.
- **Speed:** this interface does not make sends or seeding faster.
