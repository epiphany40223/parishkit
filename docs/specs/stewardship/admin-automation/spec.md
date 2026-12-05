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

Implementation is the [ADM-11 work package](../../../plans/stewardship/admin-portal.md#adm-11-admin-automation-interface).

## Administrator decisions

The Administrator decided these on October 4, 2026 (recorded on #463); what
changed from the first proposal, and why, is in [decisions](#decisions).
Items 12 to 15 came later that day, on the Administrator's reasoning that the
command line runs only on the deployment host, so anyone able to use it has
already wholly compromised the system, and it should be as useful as possible
to the real Administrator. Items 16 to 19, also on October 4, settled the
last open questions; no decision remains open.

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
   confirmation at the prompt, which `--yes` skips. Every action is audited
   under the approving Administrator.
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
  `pk-stewardship admin`, calling the same application code as the page;
- **identity:** every command runs as the named Administrator who approved its
  session, with that Administrator's current roles;
- **unattended operation:** once approved, a session runs any action its
  scope allows, including the fresh-gated ones, without the Administrator at a
  browser, for at most 30 days;
- **safeguards:** previews, version checks and the database guards wherever
  the page has them, a confirmation prompt for privileged (fresh-gated) and irreversible
  actions, and notices to every Administrator when a session is approved and
  when it takes such an action;
- **readable state:** versioned JSON documents for status and progress, and a
  machine-readable command catalog, so automation neither scrapes HTML nor
  queries tables.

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
  setup wizard stays browser-only. No action checks a sign-in's age
  ([#1547](https://github.com/epiphany40223/parishkit/issues/1547)), so the
  session does not stand in for anything: each SQL guard binds the row to a
  live session of the actor, which a command session is (see
  [SQL guards that accept automation sessions](#sql-guards-that-accept-automation-sessions)).
- Previews become **preview and confirm commands** carrying the same signed
  tokens as the page; the typed value or acknowledgement the page asks for is
  asked at the prompt, and `--yes` supplies it.
- **Automation notices** reach every Administrator's dashboard through a new
  notice store; the most important also open new fixed-text operational
  incident kinds, which the existing alert routes send by email and Slack (see
  [notifications](#notifications)).
- Views and commands share **one service layer** through a request-free
  `AdminCaller` and shared read models.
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
can do in the portal except the first-Admin setup wizard and campaign purge:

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
wizard, purge a campaign, act as anyone but its Administrator, extend its own
lifetime, approve a new session (approval needs a Google sign-in in the
browser), or print credentials. A read-only session can read status and
progress, counts and summaries, and nothing else.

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
- **Audit and notices.** Every state-changing command has its own audit event.
  Approval, **every** fresh-gated or irreversible action, every change a
  session makes to user rules or notification settings, and every refused use
  create a dashboard notice for every Administrator; the most important also
  go out by email and, when configured, Slack, as the
  [notifications](#notifications) table states. Slack is optional, so no
  notice depends on it.
- **Prompt by default.** Fresh-gated and irreversible commands show the preview
  and ask for the page's typed value; a run without a terminal fails at once
  unless it passes `--yes` explicitly.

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

`pk-stewardship admin <area> <verb> [options]`, run in the web service with
`docker compose exec -T web`, is the only interface this specification
requires. It needs no new listener, reuses the operator's existing host access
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
input, refuses to write a streamed file to a terminal (from PR 8a), and,
from PR 8b, fetches [export files](#personal-data-on-the-command-line).
It holds no other behavior: every rule stays in the package. The
[operator guide](../../../guides/stewardship-admin-automation.md) also shows
the same steps by hand. The wrapper has its own tests in CI, run against a
fake `docker` on `PATH`, covering file creation and modes, session selection,
the preamble and input forwarding, the terminal refusal for a streamed
file, and export fetching once PR 8b adds it.

The wrapper starts, stops and waits for its processes as the proposed
[process-safety spec](https://github.com/epiphany40223/parishkit/pull/2670)
asks, with the two departures below. It refuses to start (exit 2, before
anything runs) when HUP, INT, QUIT, TERM or CHLD was ignored at its start,
as under `nohup` or as a non-interactive script's background job, since a
shell can neither trap nor reset such a signal: on Linux it reads them from
`SigIgn` in `/proc/$$/status`, under bash elsewhere from `trap -p`, and any
other shell is refused with advice to run it with bash. `exports clean`
starts no job and is exempt. `export fetch`'s own download, a background job
that the shell starts with INT and QUIT ignored, is marked so that it
accepts those two, since the fetch stops it with TERM, then KILL, never INT
([#2671](https://github.com/epiphany40223/parishkit/issues/2671)).

- **No job control (departs from PS-R-003 and PS-R-004).** The run, the
  export download and the job that sends the watch's stop stay in the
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
  left and waits for the job (PS-R-011, PS-R-013, PS-R-015). The watch's
  docker client and the stop command still run in sessions of their own
  where `setsid -w` works ([watching progress](#watching-progress)).
- **No time limit of its own on the run (departs from PS-R-012).** The
  wrapper puts no limit on its `docker compose exec`, the run or `export
  fetch`'s download. The command in the container bounds its own waits
  ([correlation and logging](#correlation-and-logging): the pairing,
  `--watch` at most three hours, lock and statement timeouts); a `-` input
  is read until the caller ends it; and a prompt waits for a person
  ([command-line confirmation](#command-line-confirmation)). No one limit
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
  in the wrapper overrides the directory. The wrapper runs as the host
  operator account that runs Docker Compose (a member of the Docker group),
  not as the application user (10001). Provisioning leaves `<root>/run` owned
  by the application user with mode 0700, adds a search-only (`x`) ACL entry
  on it for each operator account, and creates
  `<root>/run/admin-automation` (or one directory per operator account) owned
  by that account with mode 0700; each session file is mode 0600 and owned by
  the same account. Deploys, image retargets and container restarts do not
  touch the directory, so sessions survive them.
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
  input, or from a terminal for a command that prompts (the wrapper lists
  them; none before PR 5); otherwise it closes input after the preamble, so an
  interactive run never waits on a terminal nobody is typing into and a
  prompt in a run without a terminal fails at once (see [command-line
  confirmation](#command-line-confirmation)). A secret given with
  `--secret-file` or `--secret-stdin` travels as one base64 line right after
  the preamble (see [secret replacement](#secret-replacement)).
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
   recovery epoch and the current authority fingerprint. It inserts the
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
  deferred), so PR 2 adds a step to it and to the backup runbook's real
  restore, after the database is restored and before `web` starts:
  `pk-stewardship revoke-automation-sessions --reason restore`. It is an
  offline operator command in the `admin-recovery` profile, on the existing
  `pk_stewardship_admin_recovery` login (which already revokes Admin sessions
  for `recover-admin`, through column grants only since #389: `SELECT` on `id`,
  `principal_id`, `revoked_at`, `expires_at`, `last_activity_at` and `version`,
  and `UPDATE` on `revoked_at`, `version`, `actor_id` and `correlation_id` of
  `stewardship_portal_session`); PR 2 adds to that login's offline grants
  `SELECT` and column-level `UPDATE` (`revoked_at`, `end_reason`, `version`,
  `updated_at`, `actor_id`, `correlation_id`) on
  `stewardship_automation_session`, and `INSERT` on the notice table; offline
  logins have no column-level grants today, so PR 2 extends `offline_grants`
  and `admit_offline_database` to declare and verify them. Like
  `recover-admin`, it runs with every online service stopped (the offline
  startup lease). It revokes every unrevoked, unexpired session with `restore`,
  writing their audit events and notices with plain `INSERT`s, and prints only
  a count. The operator may also run it with `--reason revoked_by_operator` to
  end every session at once. When OPS-06 lands, its fenced initialization step
  does the same.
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
- `pk-stewardship admin sessions` lists the principal's live sessions, newest
  approval first, without secrets or digests. `--include-ended` adds those
  that ended in the last 30 days, and `--sort` takes Automation access's
  tokens for its own sessions (`label`, `scope`, `created`, `expires`,
  `used`, `ended`, each reversed by a leading `-` written with `=`, as in
  `--sort=-ended`; default `-created`); an unknown token is `invalid`.
  Each session's `ended_at` is its revocation time or, for one that
  expired, its deadline (#621).

### Maintenance task

`cleanup_admin_sessions` runs only in tests today, so nothing deletes ended
Admin session rows in production. PR 2 adds an `automation_maintenance` task
type, executed by the general worker (`pk_stewardship_worker`) and produced
by a new scheduler producer at most once an hour (other producers, such as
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
  that cleanup. A session that simply lapsed is deleted without a
  `family_session_ended` audit event, which would be dated at cleanup
  rather than when it ended. The second deletes expired Django sessions
  that no Admin or Family session names (an unfinished Google sign-in, a
  visit that never signed in) through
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
`cleanup_admin_sessions` and the liveness check use, confirmed against the code
in PR 2: column-level `SELECT` on the session columns the cleanup reads (never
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

- **read-only:** status, progress, audited reads and report reads; no command
  that changes state, sends mail, queues work or creates or downloads an
  export;
- **full:** every command the Administrator's roles allow, including the
  fresh-gated ones.

A scope never adds a capability. Read-only is enforced in the seam, not only
by the command dispatcher: for an automation caller with read-only scope,
`authenticated_admin(activity=True)`, `admit_admin_action` and `sign_in_instant`
all refuse.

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
- `pk-stewardship admin sessions` lists the caller's own sessions, with the
  page's filter and sort (`--include-ended`, `--sort`).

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
([Home page](../admin-portal/spec.md#home-page)). "The dashboard" in the
fixed alert texts below means that line and the list it opens.

**Email and Slack** use the existing operational alert path rather than a new
mail purpose. That path is bound in SQL to operational incidents: the outbox
guard, the operational cohort and recipient bindings, the prepare and
dispatch checks, and `stewardship_ops_content_v2`, which renders fixed text
from a closed list of incident kinds and has no place for a label. It sends
to the Administrators of the active configuration and, when configured, to
Slack. So four new incident kinds are added, each with fixed text naming no
session, label or Family, which tells Administrators to review the
automation notices on the dashboard:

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
because it tells Administrators the burst is over and that the dashboard holds
the detail. `stewardship_ops_content_v1` therefore gets resolved-phase text
for the four kinds: "No further automation events of this kind in the last
hour. Review the automation notices on the Admin dashboard if you have not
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
| Other fresh-gated action through a session (pause, resume, resolution, chosen-Family test, Family portal maintenance, starting Testing cleanup, a Family-code, mail-merge or financial export) | Yes | No |
| A session changes user rules, replaces an integration key or the backup key, or changes Slack or other notification settings | Yes | `automation_policy_change`, observed when the session submits the change, before the configuration installer applies it; dispatch re-checks Administrator status, so an Administrator the change removes is not reached |
| Refused use (an unknown secret, first per host digest per hour; host mismatch; web misuse) | Yes | `automation_refused` |
| Session ended by revocation, role loss, recovery or restore | Yes | No |

Every event also appears in the [system logs](../admin-portal/spec.md#logs).
Nothing carries the secret, digests or Family data.

A row applies once a command can take its action. `go-live start` (Testing
cleanup), `go-live confirm` (the Production confirmation) and `go-live
cancel` (the pre-start withdrawal, Cancel go-live) record the `irreversible`
notice and observe `automation_irreversible` (PR 12).
`users confirm`'s high-impact changes, `integration confirm`'s Slack changes
and removals, `integration key finish-switching`, `integration key
replace` and `integration backup-key confirm` record the `policy_change`
notice and observe `automation_policy_change`. The
[delivery plan](#delivery-plan) says which commands have landed.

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

The Family keyrings load only for `delivery resolve` retrying, or
`delivery resend` resending, a Family email (#682): the `general_encryption`
and `token_public` rings the web's retry seals with, read then and checked
against the web's published receipts the same way (exit 2 when they differ,
or when a ring cannot be read). A rotation holding the credential key lock,
or a database key inventory that moved past the web's rings, refuses the
sealing inside the transaction, which rolls back: exit 3 (`unavailable`). It
never loads the code MAC ring, which preparation does not use, or the
private token ring, which the web never holds. The files are already
readable by this process (the web's user and mounts), so this adds no
access; it keeps that key material out of every other command, and a
rotation of these rings refuses only Family retries and resends.

It holds at most one database connection and closes it between `--watch`
polls.

### Command shape

- Areas and verbs use their own `argparse` subparser tree in a new module,
  `parishkit.stewardship.admin_cli`, dispatched from `cli.py` like the other
  commands; the flat option whitelist of `cli.py` is not extended per verb.
- `--config` and `--session-stdin` are required on every command, including
  `login start` and `login wait`; the wrapper supplies both.
- Identifiers are canonical UUIDs or the stable keys the pages use (schedule
  slot names, content kinds), never row positions or display labels.
- Free-text inputs the page collects (reasons, notes) are options with the
  page's limits, or `-` to read them from standard input after the preamble.
- Changes to versioned records that have no preview token take
  `--expected-version`, the `version` field of the matching read document; a
  mismatch is refused with `stale_version` and nothing changes.

### Discovering commands

Every area and verb has `--help`. `pk-stewardship admin commands` prints a
machine-readable catalog: for each command its name, the scope it needs
(`none` for the pairing commands, which run before a session exists,
`read_only` for any session, `full` for a full-scope one), whether it changes
state, whether it is fresh-gated, whether it prompts, whether it takes
`--request-key` or `--expected-version`, whether it takes `--watch`,
whether it streams a file to standard output, the audit event it records,
its options and positional arguments, its result fields and the PR that
added it. "Changes state" describes the command without optional flags:
`test families-preview` is listed as not changing state, but its `--names`
flag requests an export and records `admin_cmd_export_family_test_names`,
which the catalog names as its audit event (the only command that is not
state-changing yet names an `admin_cmd_` event). The catalog is generated
from the subparser tree and the read-model projections, and a test keeps it
complete. `commands` itself
needs no database: it checks the preamble's form and prints the catalog.

### Output documents

A command prints exactly one JSON document to standard output, unless it
runs with `--watch`, is `login start` (whose document has `final` false) or
streams a file (`logs export`, `export census`, `export limitations`,
`export roster`, `followup export`, and `export download --stream` from
PR 8b),
which writes the file's bytes alone to standard output and its one document,
success or failure, to standard error:

```json
{
  "schema": "pk-admin/1",
  "command": "mail queue",
  "correlation_id": "<uuid>",
  "ok": true,
  "final": true,
  "session": {"id": "<uuid>", "expires_at": "<instant>"},
  "result": {}
}
```

- `result` is the command's documented read model projection (see
  [read models](#read-models)). Instants are UTC ISO 8601 strings; counts are
  integers; enumerations use stored values, not translated labels; documents
  for versioned records include `version`.
- Additive changes keep `pk-admin/1`. Removing or renaming a field, or
  changing its meaning, needs `pk-admin/2` and a changelog entry in the
  operator guide. A one-time exception, not a precedent: `sessions`
  changed meaning in #621 (live only by default, and an expired session's
  `ended_at` is its deadline) and stayed on `pk-admin/1`, with a changelog
  entry, because its only readers are Administrator-run assistants and it
  mirrors Automation access (the default
  [posted on #621](https://github.com/epiphany40223/parishkit/issues/621#issuecomment-6024219079),
  pending Administrator confirmation). Every later change of meaning needs
  `pk-admin/2`, except where an entry here records otherwise.
- A documented exception: the census commands print the review decision
  stored as `approved` as `accepted`, and `census review` takes `--decision
  accepted` in its place, with no alias
  ([decision 7](../review-pipeline/spec.md#decisions),
  [#1755](https://github.com/epiphany40223/parishkit/issues/1755); see
  [reports and exports](#reports-and-exports)). This is the one enumeration
  given in the pipeline's words rather than its stored value, and it stayed
  on `pk-admin/1`, with a changelog entry, because its only readers are
  Administrator-run assistants.
- A documented exception: `delivery list --sort` changed meaning in #931
  (the Family DUID token `recipient` became `duid`, `name` was added, and
  the default moved from `-created` to `-changed`) and stayed on
  `pk-admin/1`, with a changelog entry, because the command's only users
  are the Administrator and the operator, and the Administrator's standing
  decisions are to fail forward and keep no legacy forms: no old Admin
  addresses, aliases or redirects
  ([#864](https://github.com/epiphany40223/parishkit/issues/864)). The
  command follows the page it mirrors, so a version bump would only carry
  a legacy form the Administrator declined. The same holds for `delivery
  list`'s filters in
  [#1562](https://github.com/epiphany40223/parishkit/issues/1562):
  `--search` became `--recipient` (which also takes an email address) and
  stayed on `pk-admin/1`. So did `send progress`, which became `mail queue`
  in the same issue, with no alias: its document keeps `campaign_id`,
  `mode`, `paused`, `upcoming` and `send` unchanged and adds the queue's
  counts, with a changelog entry.
- A documented exception: the `content` commands' state value `custom`
  was renamed `edited` (#1404) and stayed on `pk-admin/1`, with a guide
  changelog entry, for the same reasons as the #931 exception above.
- A documented exception: removing quick updates
  ([#1147](https://github.com/epiphany40223/parishkit/issues/1147)) removed
  the fields `delta_succeeded_at`, `delta_failed_at` and `delta_refresh`
  from the refresh status in `pk-admin status`'s `source` member and in
  `pk-admin refresh status`, and `delta_succeeded_at` from
  `pk-admin system health`'s `source` member; `integration set
  --refresh-schedule` (and `integration preview` and `integration
  schedule-preview`) now refuse a rule of `kind` `quick`, which they
  accepted when it repeated one `integration show` printed, and
  `integration show` no longer prints a stored schedule's quick rules (or a
  skip that matched only their times). These stayed on `pk-admin/1`, with a
  guide changelog entry, at the Administrator's explicit request (an
  acceptance criterion of #1147), for the same reasons as the #931
  exception above.
- Output never contains credentials, session secrets or digests, Family
  access tokens, cipher material or exception text. Family-level personal data
  follows [personal data on the command line](#personal-data-on-the-command-line).
- Prompts, warnings and structured logs go to standard error, never standard
  output.

### Watching progress

`--watch SECONDS` (2 to 300) repeats a passive read and prints
newline-delimited JSON: one complete document per poll, `final` false until
the last. The last document has `final` true and its exit code is the
command's. Only the first read records the page's view event, as a page's
passive polls record none. The interval's maximum keeps every poll well
inside the command session's 60-minute idle limit. A watch stops when:

- the read reaches a terminal state (exit 0);
- `--timeout` passes (default and maximum three hours, matching the progress
  page's give-up limit; exit 7, `watch_timeout`, with the last state). The
  process log's `task_timed_out` WARNING (`timeout=automation_watch`, with
  the limit and elapsed seconds) also names the watched command
  (`watched_command`, its catalog name) and, for a watch that follows one
  record, that record's UUID (`subject_id`)
  ([#807](https://github.com/epiphany40223/parishkit/issues/807); the
  timeout-logging rule is the operations specification's
  [observability and health](../operations/spec.md#observability-and-health) section);
- the process receives SIGINT (exit 7, `watch_interrupted`, with the last
  state and no traceback). `docker exec` forwards no signal, so the host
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
  as PS-R-014 and PS-R-007 of the proposed
  [process-safety spec](https://github.com/epiphany40223/parishkit/pull/2670)
  ask; a log that cannot be written changes nothing else. The watch's docker
  client and the stop command run in their own sessions (`setsid -w`, where
  it works), so the terminal's SIGINT, on which `docker compose` exits at
  once, cannot cut that document or a second Ctrl-C the stop off. It then
  stops its own processes and exits 130, 131, 143 or 129
  ([#598](https://github.com/epiphany40223/parishkit/issues/598)). Only a
  watch, a passive read, is signalled; any other interrupted command runs
  to its end in the container, so a write never becomes an unknown outcome;
- the automation session ends or expires (exit 5);
- a database or Valkey outage interrupts a poll (exit 3, `unavailable`,
  with no last state; read again).

`--timeout` without `--watch` is a usage error (exit 2), never ignored.

Each poll re-checks that the automation session is live. A Family send that
outlasts an hour needs no renewal. The heartbeat (see
[command sessions](#command-sessions)) renews only a command session that is
still live, so it never revives one that ended or idled out.

### Exit codes and errors

| Exit | Meaning | `error.code` |
| --- | --- | --- |
| 0 | Done | none |
| 1 | Refused by the application; nothing changed | `denied`, `invalid`, `stale_version`, `not_available` |
| 2 | Usage, configuration or admission error before any command ran, or a keyring this process must load (the signing keyring at admission; the Family code keyring for `export directory` and `export postal`; the Family keyrings when `delivery resolve` retries a Family email) that differs from the running web's (nothing changed) | `usage`, `configuration`, `credential_mismatch` |
| 3 | Temporarily unavailable before any change; retry | `unavailable`, `busy`, `internal` |
| 4 | Confirmation not given; nothing changed | `confirmation_required` |
| 5 | No usable automation session, or pairing not finished | `session_missing`, `session_ended`, `pairing_pending`, `pairing_expired` |
| 6 | Outcome unknown, or done in part; read status or repeat with the same key or token | `outcome_unknown`, `partial` |
| 7 | Watch timed out or was stopped | `watch_timeout`, `watch_interrupted` |

On failure `ok` is false and `error` holds `code`, the same user-facing
`message` the page would show (never exception text or paths), the request key
or receipt when one exists.
Field errors reuse the closed `web.contracts.ErrorCode` values with
server-owned field identifiers. A command that answers with one of its
page's own refusals may add `reason`, the page's closed reason code (the
[Update ParishSoft commands](#update-parishsoft-commands) do), and takes the
exit code it gives that refusal before the table below applies.

Exceptions map in this order, and the first match wins. Order matters:
`StartupBusy` subclasses `ConfigError`, and `UserFacingDenied` subclasses
`PermissionError`.

| Exception | Exit |
| --- | --- |
| `StartupBusy`, `LimiterUnavailable` (from a shared domain function), Valkey errors, `DatabaseError` from connection failure, too many connections, lock or statement timeout, or serialization failure, raised before the command's commit | 3 |
| `AuthorityChanging` (a configuration change activating) at any point, admission included; and in a read, any other `ConfigError` after admission (a stuck activation, a restore under review, YAML and database disagreeing), as `unavailable` | 3 |
| Usage errors, other `ConfigError` raised during admission, credential receipt mismatch | 2 |
| Confirmation declined, or end of input at the prompt | 4 |
| Automation session missing, ended, expired or revoked, a host mismatch, a command session ended by a role change, or pairing not finished, including `UserFacingDenied` for an ended session | 5 |
| `PermissionError`, `ValueError`, `StaleRecordError`, other `ConfigError` raised by a domain function, and a database guard's refusal (SQLSTATE class 23, 42501 or P0001) that its command does not map otherwise, as `denied` | 1 |
| `admin_reads.NotAvailable` (an unknown task or campaign, no current campaign, or the first campaign can't be created now), and `ObjectDoesNotExist` from a command that changes nothing, as `not_available`; a bare `LookupError` or `KeyError` is a bug (`internal`) | 1 |
| Any error after a durable commit (for example an export queued but its download failed), or an unexpected error in a state-changing command | 6 |
| An unexpected error in a read | 3, with `internal`; retry at most once, then report it |

A refusal says that nothing was done or sent only where exit 1, 3 or 4
guarantees it.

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
made), `failure_kind` is the category, and `command` is the command's catalog
name. It never holds exception text, the exception's type, arguments, the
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
[same checks as the page](#same-checks-as-the-page)) are part of the command,
so a capability denial is a refusal after admission.

- **Exit 1** (`denied`, `invalid`, `stale_version`, `not_available`) writes
  the durable entry once the session's Administrator is known: `command`,
  the catalog name, in place of `route`, with `codes`, `fields` and
  `reason`. Its level follows the reason, as on the page: `denied` is
  WARNING; `invalid`, `stale_version`
  and `not_available` are INFO unless their reason is a server-state one.
  The values are found as the page finds them. `reason` is the refusal's
  own closed reason (`web.refusals.reason_of`), else `unexpected_fields`
  when a problem names a key or id the caller sent that the command does
  not have, else `unclassified` with its `exception_class`. `codes` is the
  error's code, then each field problem's code. `mode` is the global mode.
  A scope denial (a read-only session running a full-scope command) names
  the session's Administrator too. An exit-1 refusal before the
  Administrator is known (a command with no session, or one refused
  before admission) has its line only.
- **`fields` is an allow-list.** A name is recorded only when the command
  marked its problem with a server-owned name where it raised it: a page
  form's own field, as `window-start_date`, `schedules-time` or
  `campaign-name`, never the row's id or the change's label that
  `error.fields` shows. Any other problem gives its code only, so a key,
  a schedule or file ID or a workbook sheet name the caller sent is never
  recorded. A problem about a key or id the command does not have (a
  member that is not a Campaign settings, parish profile or integration
  settings field, or a schedule id no saved schedule has) is counted in
  `unexpected_count` with reason `unexpected_fields`, as the page counts
  submitted names its form does not have, and never named.
- **Exit 2** never writes a durable entry, wherever it is raised (while
  the arguments are parsed, or by a command's own argument checks after
  admission): a usage error is the command line's own check, not the
  page's refusal of input, and `configuration` and `credential_mismatch`
  are not input.

Every exit-1 and exit-2 refusal first writes one structured
`admin_input_refused` line to standard error, with the same allow-listed
keys: exit 1 at the entry's level, naming the actor when one is known,
even when the durable write cannot be made; exit 2 with reason `usage`
(INFO), `configuration` or `credential_mismatch` (WARNING), never the
arguments and never an actor, with `command` when the refusal comes from
the command's run (not from the argument checks before it, whose document
names no command either). Other exits are not input refusals and are not
recorded as one. A refused automation session (exit 5) is recorded by
`automation_session_refused`
([audit attribution](#audit-attribution)), not by
this entry.

The actor is the session's Administrator, as for
[audit attribution](#audit-attribution), and the correlation is the
invocation's. The entry is written on the same kind of private
short-lived connection the failure entry above uses, opened after the
command's own connections are closed, so the process still holds one
connection at a time; the mode is read before they are closed. The lock,
the count and the insert run in one transaction on that connection, with
the page's 2-second statement and 1-second lock limits. The failure
entry's own rules are unchanged: it still names no actor.

## Authorization, confirmation and audit

### Same checks as the page

A command performs the same admission as its page, in the same transaction
order, on its command session: current principal and capability (for example
`CONFIGURE` for refresh and schedules, `BACKGROUND_WORK` for task retries,
`CAMPAIGN_REPORT` for campaign reports, `SYSTEM_LOGS` for logs), object scope,
current campaign and runtime mode, then the domain function and its SQL guard.
The automation scope is checked first and can only narrow the result.
Browser-specific defenses (CSRF, `SameSite` cookies, the HTML form field
whitelist) are replaced by the automation channel check; no web request can
select the command path. A state-changing command's admission records
activity (`activity=True`) as a page action does.

### Fresh-gated actions from the command line

The name is historical: before
[#1547](https://github.com/epiphany40223/parishkit/issues/1547) these
actions needed a Google sign-in within the last five minutes on the page.
No Admin action checks a sign-in's age any more (see
[identity and session security](../architecture/spec.md#identity-and-session-security)),
so "fresh-gated" now simply means a privileged command, and the catalog's
`fresh_gated` field, the `automation_fresh_gate` event and the `fresh_gated`
notice keep their names for compatibility. A **full-scope, live automation
session** runs these commands, with no browser step:

- the delivery controls: pause (including the emergency pause), resume and
  closed-campaign resolution;
- chosen-Family test sends;
- Family portal maintenance (closing and reopening the Family portal);
- the Production confirmation;
- pre-start withdrawal;
- integration key replacement, finish switching and the backup key change
  (see [secret replacement](#secret-replacement));
- the [System health](../admin-portal/spec.md#health-actions) actions
  (ADM-13): take a backup now, accept a large ParishSoft change once, and
  turn off debug logging. None of them was built before PR 5 (ADM-13 PR 3
  to PR 6), so PR 5's migration amended no ADM-13 guard, and each action's
  SQL guard accepts `stewardship_automation_fresh_v1` from the start (see
  [shared rules for health actions](../admin-portal/spec.md#shared-rules-for-health-actions)).
  Clearing a halted mail sender (ADM-13 PR 4a) came after the recent
  sign-in requirement was removed
  ([#1547](https://github.com/epiphany40223/parishkit/issues/1547)), so it
  is not on this list: its guard needs only a live session;
- the code and financial reads and files
  ([#547](https://github.com/epiphany40223/parishkit/issues/547)): creating
  a Family-directory, mail-merge, Family timeline or financial export,
  which PR 8's `export directory`, `export postal`, `export family-timeline`
  and `export financial` run,
  and the campaign archive workbook, which `export archive` runs
  ([#1018](https://github.com/epiphany40223/parishkit/issues/1018) part (a));
- integration setting changes (PR 10's `integration confirm`, including
  removing an integration) and starting Testing cleanup (PR 12's `go-live
  start`)
  ([#547](https://github.com/epiphany40223/parishkit/issues/547)).

In Python, `sign_in_instant` (in `accounts.sessions`) takes the caller. For a
web caller it returns the admitted session's Google sign-in instant, whatever
its age. For an automation caller it locks the automation session row
(`FOR SHARE`), requires it live and `full`, records the
[audit event and notice](#notifications), and returns the command session's
`authenticated_at`, which the domain function writes into its record as the
page writes its session's sign-in instant. A read-only or no-longer-live
session is refused (`denied`). Each command reuses the service below its view,
so it runs the view's check rather than skipping it.

Testing cleanup is also irreversible and asks for an acknowledgement, and
prompts like the other fresh-gated actions. The Production confirmation needs
only completed cleanup, not a sign-in after it. The first design's per-action
browser approval for cleanup, confirmation and withdrawal is removed.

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
command line (decision 15) through the same service functions, validation,
sealing, confirmation and audit as the portal, and the same
[credential installer protocol](../../../guides/stewardship-credential-installers.md),
unchanged. The database and `sign_in_instant` side below is built (PR 5a),
and so are `integration key replace`, the backup key commands and the
wrapper's secret input
([#463](https://github.com/epiphany40223/parishkit/issues/463)).

- **Which commands.** The wrapper's `secret_row` table names, for each
  command that takes a value it reads itself, the file option, the
  standard input option, the line's tag and the page's limit:
  `integration key replace` (`--secret-file`, `--secret-stdin`,
  `pk-admin-secret/1`, 128 KiB), `integration backup-key challenge`
  (`--public-key-file` only, `pk-admin-public-key/1`,
  `backup_key.MAX_KEY_TEXT`, 16,384 bytes, #2548: not the 4,096-character
  key limit itself, so a private key, even as bare base64, arrives whole
  and the command's parser names it first, in the order of the operations
  specification's
  [admitted public keys](../operations/spec.md#admitted-public-keys)) and
  `integration backup-key preview` (`--code-file`, `--code-stdin`,
  `pk-admin-proof/1`, 200 bytes; the page's field limit,
  `backup_key.MAX_FIELD`). It accepts each option only for its command,
  only once, and never with a `-` input: standard input then carries the
  value. In the command line the container sees, `--X-file PATH` becomes
  `--X-stdin`, so the path never reaches it either; `--public-key-stdin` is
  the container's alone and refused from the operator. The rest of this
  section says "key" for any of the three values; a piped value needs
  `--yes` only for a command that prompts.
- **Reading a secret file.** `--secret-file PATH` first refuses a path that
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
- **Reading standard input.** `--secret-stdin` from a terminal turns echo off
  (refusing with exit 2 if it cannot; restored by the `EXIT` trap on every
  exit path, an interruption's included) and reads until Ctrl-D, so a
  multi-line Google Workspace service-account JSON can be pasted; echo comes
  back on for the prompt's one answer line. At a terminal the wrapper never
  returns before the key is read to its end: if the command ends first (a
  refusal such as Staff's `denied`, an ended session, the web container or
  docker missing), the operator may still be pasting, and a returned shell
  would run the key as a command and keep it in its history. So the
  wrapper stops the writer's key reader (`head`, found by walking the
  input writer's process tree while the writer is still a running job,
  never by a PID kept in a file, which could name a process already reaped:
  PS-R-009 and PS-R-011 of the proposed
  [process-safety spec](https://github.com/epiphany40223/parishkit/pull/2670);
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
  whose `private_key` line is longer, is given with `--secret-file` on
  macOS. Piped `--secret-stdin` requires
  `--yes`, checked before anything is read, because the same input cannot
  also answer the prompt. The operator guide warns against `echo <key> |`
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
  `invalid` at `key`), a NUL refused, and surrounding whitespace stripped
  for every target except `google_workspace`, whose JSON is kept as given.
  An empty key is `required` at `key` (on the page, blank keeps the current
  key). A Google Workspace or Slack key then gets the page's format check
  under the deployment profile (`admit_candidate`). It is sealed in process
  as the receiving view does and the plain value dropped; it is never
  written to output, logs, exceptions or the audit trail.
- **Commands.** `integration key replace TARGET --expected-version V
  (--secret-file PATH | --secret-stdin) [--changes JSON] [--yes]`
  (`parishsoft`, `google_workspace` or `slack`; `google_workspace` holds the
  mail key; Slack's token and channel go together, as on the page) runs the
  page's validation, prints what will change (never the key or its
  fingerprint), prompts, and submits the sealed request; see
  [Integrations and credentials](#integrations-and-credentials).
  `integration key status --watch` follows staged, testing, installing and
  acknowledged progress, and `integration key finish-switching-preview`
  and `integration key finish-switching` are the settings page's **Finish
  switching to the new key** confirmation (its review dialog, #1568), the
  confirmation prompting.
  A failed or expired change leaves the old key installed, as on the
  page. Dismissing a finished change's line is `integration dismiss`; the
  status and Finish switching commands are described in
  [Integrations and credentials](#integrations-and-credentials).
- **Backup key.** Three steps, as on the page: `integration backup-key
  challenge --public-key-file <path>` takes the PEM public key `openssl`
  wrote and returns the proof-of-possession challenge with the page's fixed
  `openssl` commands; `integration backup-key preview --intent <token>
  --code-file <path>|--code-stdin` submits the proof; and
  `integration backup-key confirm --token …` prompts and makes the same
  configuration request and `backup_key_replaced` security event as the page.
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
  characters is `key_too_long`). A code over 200 bytes, or a value that
  is not UTF-8, is `invalid` at `public_key` or `code`, never quoting it.
  Its configuration request records the session's sign-in instant through
  `sign_in_instant`, as the page does, and needs no SQL change. See
  [Integrations and credentials](#integrations-and-credentials) for each
  step.
- **Setup wizard credentials** stay with the one-time first-Admin wizard,
  which is a permanent exemption (see [setup wizard](#setup-wizard)); its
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

Prompting commands land in PR 5 or later, with the prompt itself. Every
fresh-gated command, every Testing cleanup and every command whose page
asks for a typed value or an irreversibility acknowledgement asks at the
prompt before it acts. It writes the preview summary (campaign, counts, what
cannot be undone) to standard error, then asks for the page's typed value
(`Production` for the Production confirmation) or otherwise `yes`, reading the
answer from standard input after the preamble. Any other answer, or end of
input, changes nothing and exits 4 with `confirmation_required`; because the
wrapper closes input when it has no terminal, a run without a terminal and
without `--yes` fails at once.

`--yes` answers every prompt in that invocation, and the command passes the
typed value and acknowledgement to the domain function exactly as the page
does after a person types them. A prompting command that reads a `-` input
requires `--yes`. The structured log records `confirmation` as `prompt` or
`yes` for each prompting command; the audit trail does not record it.

From PR 5b, `admin_cli.confirm` implements this: the answer is one line of
at most 256 bytes, compared exactly after its line ending and surrounding
ASCII spaces are trimmed; the log field rides on the command's
`task_started` line. A command asks before it opens the action's
transaction, so no lock is held while a person reads and types. The host
wrapper forwards exactly one answer line from the terminal and stops
waiting for it once the command has finished. A command declares that it prompts in the catalog
(`prompts`), which gives it `--yes`, and adds its full name (words joined by
`_`) to the host wrapper's `PROMPTING` list so the wrapper forwards a terminal's input.
`test_pk_admin.py` checks that list against the catalog; a prompting
command that accepts only `--yes` is left out of it by name. PR 6b's
`test sample`, PR 6c's `test families`, PR 9c's `delivery resend` and
`delivery refusal-clear`, PR 7a's `portal maintenance set`, PR 7b's `send
confirm` and #463's `files delete` are prompting commands.

Waits for a person have no time limit, and PS-R-012 of the proposed
[process-safety spec](https://github.com/epiphany40223/parishkit/pull/2670)
asks that this spec say why: the prompt's answer line, and at a terminal the
key's paste and the reading of what is still pasted to Ctrl-D ([secret
replacement](#secret-replacement)). They happen only when standard input is
a terminal, so an unattended run never reaches them, and a prompt without a
terminal fails at once. The command asks before it opens the action's
transaction, so no lock is held while a person reads and types. A limit on
reading the rest of a paste would hand the terminal back mid-paste and put
the key into the shell and its history, which that reading exists to
prevent. The person ends any of them with Ctrl-D, with Ctrl-C or by closing
the terminal (HUP), which the wrapper handles.

A prompting or confirming command checks its page's capability first,
renewing nothing, before it reads an input, looks anything up or prompts
([#1339](https://github.com/epiphany40223/parishkit/issues/1339),
[#1341](https://github.com/epiphany40223/parishkit/issues/1341)): a
full-scope session whose user no longer holds the capability (an
Administrator who is now Staff) is `denied` with no prompt, never
`invalid`, `stale_version` or `not_available`, and learns nothing of the
state the prompt would describe. The capability is the action's own, so a
command Staff may run (`export financial`, `export directory`, `export
postal`, `export family-timeline`, `followup bulk`,
`followup roster-bulk`) still prompts Staff;
the action then admits again as its page's post does.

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
- **Command events.** Each state-changing command records one event of type
  `admin_cmd_<area>_<verb>` (for example `admin_cmd_refresh_start`), with the
  Administrator as actor, the **automation session UUID** as subject, the
  invocation's correlation ID, and context `outcome` only. Because the session
  row is kept, this event identifies the channel, label and approver
  permanently.
- **Fresh gates.** When an automation session runs a
  [fresh-gated (privileged) action](#fresh-gated-actions-from-the-command-line)
  (from PR 5b), the state-changing command records one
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
  incident are recorded by the cleanup command itself (`go-live start`'s
  `record` hook, in the same transaction, PR 12).
- **Read commands** record exactly the view events the page records (for
  example `delivery_viewed`, `system_logs_viewed`), and
  no others.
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
of `succeeded`, `denied` or `failed`. Command names map to event types by
lowercasing and replacing hyphens and spaces with `_`, so
`go-live confirm-preview` becomes `admin_cmd_go_live_confirm_preview`. A test
checks that every command's type matches the event-type pattern within 64
characters.

The logs page shows "via automation session *label*" on every event that
carries an automation session UUID as subject or shares a correlation ID with
an `admin_cmd_*` event.

## Previews and confirmations

### Preview and confirm

Where the page shows a server-built preview and a confirm button, the command
line has a `preview` verb and a `confirm` verb. `preview` runs the same preview
function and prints its summary plus `preview.token`, the same signed binding
the page embeds. `confirm --token <token>` (or `--token -` for standard input)
calls the same confirm function, which re-checks authority, versions,
inventory and expiry exactly as for the page, after the
[confirmation prompt](#command-line-confirmation) where one applies. Tokens are
bound to the portal user, not the channel, so a preview made in the browser can
be confirmed from the command line and vice versa.

A token is not a secret but is single-intent and expires on the page's limit,
fifteen or five minutes as the Admin portal's
[preview lifetimes](../admin-portal/spec.md#preview-lifetimes) list. An
expired or stale token is refused with
`stale_version`, and the operator previews again.

### Typed confirmations and acknowledgements

The values the page makes a person type or tick are asked at the prompt, not
taken from options, so a script must either answer the prompt or pass `--yes`
deliberately:

- Testing cleanup and pre-start withdrawal (whose deleted Testing data cannot
  be restored): the irreversibility acknowledgement, answered `yes`;
- Production confirmation: the typed value `Production`;
- a sample test email while an earlier test's outcome is unknown (PR 6b):
  the page's acknowledgement, answered `yes`;
- a chosen-Family test (PR 6c): the page's acknowledgement that real Family
  data goes to the Testing recipient, answered `yes`;
- a delivery's duplicate-risk resend and a refused address's clearance
  (PR 9c): the page's acknowledgement, shown at the prompt and answered
  `yes`;
- a reason where the page asks for one: `--reason` (or `-`), which is input,
  not confirmation, and `--yes` does not supply it;
- later guarded workflows (reopen, archive, return to Testing): their own
  typed values, defined when those workflows land.

### Idempotency and retries

- Keyed commands (refresh, test sends, configuration requests, exports,
  task retries, delivery resolutions and resends, refusal clearances)
  accept `--request-key <uuid4>`. Clients should pass their own key.
  Without one the command generates a key and writes it to standard error before it acts, so
  it survives a crash, and also returns it in the result. Repeating a command
  with the same key returns the original durable receipt, as a repeated page
  submission does.
- Token-based confirms are idempotent through the binding key.
- After exit 6 the operator reads status or repeats with the same key or
  token; a command never guesses that a failure means nothing happened.

## Shared service layer

### Caller seam

Today the command modules (`delivery_control_commands`, `go_live_commands`,
`confirmation_commands`, `withdrawal_commands`, `campaign_family_test` and
others) and several read helpers take a Django `request`, but use only its
session, its `PortalSession` and its CSRF state. The seam replaces that
parameter with an `AdminCaller` in a new module,
`parishkit.stewardship.accounts.admin_caller`. It is distinct from the
existing chrome module `accounts/admin_context.py`. Its fields:

- `session`: the Django session store, holding the recovery epoch, the
  authority fingerprint and, for automation, the marker;
- `portal_session`: the locked `PortalSession` row (the command session for
  automation), set by admission where views set `request.portal_session`
  today;
- `principal`: the admitted principal, set by admission;
- `channel`: `web` or `automation`, set only by its constructor;
- `automation_session_id` and `scope`: the automation session and its scope;
  `None` and `full` for `web`;
- `correlation_id`: the request's or invocation's correlation ID;
- `campaign_id`: the campaign the caller targets, where there is one.

`AdminCaller.from_request(request)` is the only web constructor. It asserts
the CSRF-processed POST under `/admin/` that `admit_admin_action` asserts today,
for state-changing calls. On authority rotation it keeps today's behavior,
including `rotate_token(request)`. `AdminCaller.from_automation(secret,
host_digest)` is the only command-line constructor; it performs the
[command session](#command-sessions) admission. It is called only from
`admin_cli`, which a test enforces. It never rotates and never touches CSRF.

`principal`, `authenticated_admin`, `sign_in_instant`,
`admit_admin_action` and the domain command functions take the caller, and
every existing check stays in them. Views keep form parsing and rendering
only; command modules keep every rule.

### Extractions by PR

Logic that lives in views moves to service modules in the PR that first needs
it, in its own commit, with existing view tests unchanged except for call
signatures:

- **PR 1:** `sessions.authenticated_admin`, `sign_in_instant`,
  `privileged_actions.admit_admin_action` and `_actor`,
  `admin_editing.principal`.
- **PR 3a:** the home summary's caller use (`admin_dashboard.observe`);
  `presence.active_families` (counts only, `presence.active_count`); send
  progress and history reads from `send_progress_views` and
  `send_history_views` (`jobs.send_reads`); background task reads from
  `jobs/views` (`jobs.task_reads`); the schedule read from `schedule_views`
  (`accounts.schedule_reads`).
- **PR 3b:** `go_live_inputs.collect_inputs` and the Production progress
  read (`confirmation_progress.progress`) take the caller, and the
  readiness page's recent cleanup requests move to
  `go_live_inputs.recent_cleanup_requests`.
- **PR 4:** the schedule preview and confirm from `schedule_views._preview`
  and its POST handling; configuration request status from
  `ministry_views.configuration_request`.
- **PR 5:** the automation branch of `sign_in_instant` at every call site listed
  under [fresh-gated actions](#fresh-gated-actions-from-the-command-line) and
  [secret replacement](#secret-replacement), including the post-cleanup check
  in `confirmation_commands` (removed by #1547).
- **PR 6a:** the refresh request and the page's read from `refresh_views`
  (`request_manual_refresh`, `read_refresh_page`).
- **PR 6b:** the sample test page's list as `campaign_mail.recent_tests`.
- **PR 6c:** chosen-Family tests (`campaign_family_test`).
- **PR 7:** `delivery_control_commands` onto the caller (PR 7b); its
  read, `send controls`, moved the page's status into a request-free
  `delivery_control_commands.controls`, which the page now calls. The
  previews and `confirm` already took the caller through `principal` and
  `sign_in_instant`, so the controls needed only `confirm`'s optional
  `record` hook, which the page does not pass. The
  maintenance switch (PR 7a) needed none: `family_maintenance.current_state`
  and `set_closed` were already request-free, and the command adds the
  fresh gate in its own transaction; `set_closed` raises `AlreadySet` (a
  `ValueError`, so the page is unchanged) for a no-op, which the command
  reports as `stale_version`.
- **PR 8a:** the log reads and export from `log_views` (`audit.log_reads`).
- **PR 8b:** the download's grant consumption and guarded read from
  `export_views.download_with_grant` (`prepare_download`), and the status
  read with its stored file's receipt (`export_services.export_state`).
- **PR 8c to 8h:** report reads and the Family-level exports from the
  report and export views; for `digest list`, the Emailed reports page's
  lists (both retired, and replaced by `report-email list` and `sends`
  through `report_email_list.listing`, in #1786). `report source-form` needed none: the
  page's admission and `blocked_families` were already request-free.
- **PR 9a:** `delivery_views.preparation_retry` and
  `export_views.retry_cleanup_command`, with the delivery views' admission and
  command scope (`jobs.task_retries`).
- **PR 9b:** the delivery and refusal reads from `delivery_views`
  (`jobs.delivery_reads`), and delivery resolution through the page's
  command scope.
- **PR 9c:** the delivery page's resend through the same scope, and the
  refusal page's clearance (`jobs.delivery_admin.clear_recipient_refusal`).
- **PR 10:** campaign, content, Ministry, parish, branding and integration
  settings (including the backup folder probe) from `campaign_views`,
  `content_views`, `campaign_ministry_changes`, `share_views`, `parish_views`,
  `ministry_views` and `integration_views`. `files list` needed none: the
  hosted file page's row builder was already request-free; `files delete`
  and `files rename` only add a `record` callback to
  `hosted_file_uses.delete_many` and `rename`, so the command's event shares
  their transaction. `content list` needed none (the catalog's row builder
  was already request-free); `content history` moved the history page's
  read into `content_history.retained_content`, which the page now calls.
  `artwork show` moved Campaign images' current-image query into
  `artwork_views.current_images`, which the page now calls;
  `artwork remove-preview` moved its removal review into
  `artwork_views.review_removal`, which the page's review now calls;
  `content show` moved the editor GET's lookup (the slot check, the saved
  record and the folded closing note) into `content_views.editor_content`,
  which the page now calls. `content preview` moved the email tables'
  Delete build into `content_delete_views.review_deletion` (and its choice
  check into `chosen_ids`) and the editors' plain-text conversion into
  `content_views.plain_text`, which the pages now call; `content preview
  --edit` moved the editor's Preview changes build (after the form, up to
  the signed preview and the review's samples) into
  `content_views.review_change`, and its salt into `preview_salt`, which
  the editor now calls (#1873).
  `parish show`, `ministries list` and `campaign shares` needed none: the
  pages' profile, catalog and campaign-target reads were already
  request-free; `branding show` moved the logo page's current-logo query
  into `branding_slots.current_assets`, which the page now calls.
  `branding preview` moved the upload's staging (after the page's field
  checks) into `branding_views.stage_upload`, which the page now calls,
  and adds a `record` callback to `branding_staging.stage_branding`;
  a staged upload's owning sign-in is `branding_staging.sign_in`, which
  is the request's own portal session on the web, unchanged (#1865).
  `parish preview` moved the parish page's review (after form validation)
  into `parish_views.review_change`, which the page's Review now calls.
  `integration list`, `integration show` and `integration status` moved the
  list's rows, the key change line and the backup status into
  `integration_views.integration_list`, `key_summary` and `backup_state`,
  which the pages now call. `integration preview` moved the settings page's
  Save review (after its local and key checks) and its Remove review into
  `integration_views.review_settings` and `review_removal`, which the
  page's Save and Remove now call. `integration backup-probe` moved Test
  access's checks and queueing (after its field check) into
  `integration_views.queue_probe`, which the page now calls; `integration
  dismiss` needed none: `integration_credentials.dismiss` now returns
  whether it dismissed and takes a callback, so the command's event shares
  its transaction. `integration key status` and the Finish switching
  commands needed none: they call the pages' own `secret_request_status`,
  `_selectable`, `_selection` and `_changes` (which now also names each
  setting's stored field). `integration key replace` moved the Save with a
  key's request-free tail into `integration_views.sign_key_intent` (the key
  field's signed intent), `key_intent` and `stage_key`, which the page now
  calls; `save_credential` takes an `attach` callback for the selection
  request's transaction and checks the caller's session first in its own
  transaction without recording it; `admit_admin_action` and
  `sealed_secret_request` take the caller's authority runtime (the web's
  when left out).
  `workgroup preview` moved the No-reminders WorkGroup page's review into
  `reminder_workgroup_views.review_change`, which the page's Review now
  calls (`workgroup show` needed none: the page's campaign check and
  `source.workgroups.current_evidence` were already request-free).
  `campaign preview` moved Campaign settings' Review into
  `campaign_views.review_settings` (the locked-field check and the draft,
  live and Ministries reviews, each returning the review instead of a
  response), and `campaign confirm` its Apply routing into
  `campaign_views.confirm_route`; the page now calls both.
  `campaign create-preview` and `campaign create` (#1899) needed none:
  Create the campaign's admission, form, Review and Apply recheck
  (`campaign_create_views._admitted`, `creation_form`, `creation_review`,
  `_scope`) were already request-free.
  `campaign shares-preview` moved Share options' review (after the page's
  version and formset checks) into `option_editing.review_options`, which
  the page's Review now calls; `campaign shares-confirm` needed none, as
  the page's Apply is `confirm_intent` with its salt and
  `campaign_views._scope`.
- **PR 11:** user, event and follow-up actions from their views (the users
  model of #952 replaces the rule actions; #922 retired the assignment and
  Chairperson actions). The event acknowledgements moved each view's
  transaction into a request-free `acknowledge_now` in
  `security_event_views` and `critical_event_views`, which the views now
  call. PR 11b's roster tick and information follow-up needed none: the
  commands call the pages' own admissions and services
  (`set_roster_entered`, `mark_many_entered`, `update_information`) and
  the information page's request-free `information_page` and
  `information_history`. PR 11c's `followup export` moved the queue
  download's read and writer into a request-free
  `ministry_followup_exports.export_body` and its file name into
  `export_file_name`, which the page's view now calls.
- **PR 12:** the Go live page's actions. The three review dialogs' Apply
  moved into request-free functions the views now call and the commands
  call too: `go_live_views.start_reviewed` (Start go-live, whose
  session-kept check and its failure memo stay with the view as
  callbacks), `go_live_confirm_views.apply_review` (Confirm Production) and
  `confirmation_views.review_cancel` and `apply_cancel` (Cancel go-live).
  Their owners (`go_live_commands.start_cleanup`,
  `confirmation_commands.confirm`, `withdrawal_commands.withdraw`) gained a
  `record` hook for the command's own event. The Prepare step's controls
  (`go_live_prepare_views._retry`, `_again`, `_stop`), Check's retry of a
  failed stop (`go_live_views._retry_stop`) and the Production preparation
  retry (`confirmation_progress.retry_shown`, which now takes a caller)
  already took one. The Testing responses list reads
  `cleanup_preview.cleanup_families`, as its page does.

### Read models

Each read comes from the function the page uses, returning a typed object. A
read model's `to_document()` is a **defined projection**, not a copy of what
the template shows. Its fields are listed in the operator guide and the
[command catalog](#discovering-commands) and contain no Family names, emails,
addresses, phone numbers, manual codes, access tokens or financial detail.
The page and the command read through that same function, moved out of the
view into a request-free module (`admin_dashboard.observe`,
`jobs.task_reads`, `jobs.send_reads`, `accounts.schedule_reads`) or, where
the read already lived outside the view, taking the caller instead of the
request (`go_live_inputs.collect_inputs`, `confirmation_progress.progress`),
so they cannot drift in what they read. Templates keep rendering from that
function's result, so the pages are unchanged; the document is the read
model's projection of the same result. Read models never take the
`request`.

### Rules for new Admin actions

From PR 3, where the route-parity test lands:

- every new Admin action or read lands with its service function, its command
  and tests through both paths, or with an exemption recorded in the
  [action inventory](#action-inventory); this includes new actions on an
  existing page, not only new URL names;
- a new privileged (fresh-gated) action states whether automation may run
  it; if so, it records the sign-in instant through `sign_in_instant` and its
  SQL guard binds the row to a live session of the actor; if not, its
  specification says how it refuses an automation caller;
- the route-parity test lists every `admin:` URL name and fails when one has
  neither a command nor an exemption in `admin_parity.LEDGER`, or when an
  entry names no route. Exemptions are **permanent** (web-only
  by nature, with the reason), **pending** (with the PR that removes them) or
  **deferred** (waiting on a decision, which is named).

## Personal data on the command line

Command output can end up in terminal scrollback and an assistant's context.
This limits accidents; it does not hide data from the host operator (see
[threat model](#threat-model)).

- Status and progress commands return counts, states and identifiers only.
- Reads whose page shows Family-level personal data (Family codes,
  directories, financial detail, information and Ministry follow-up items,
  delivery recipients, the Testing Families list, the names behind
  chosen-Family test DUIDs) are offered only as export commands. These need
  full scope.
- **Fetching an export.** The web container keeps nothing: its `/tmp` is a
  `tmpfs` that `docker compose cp` cannot read, and export storage is owned by
  the application user. `pk-admin export fetch <export UUID>` first runs
  `export status`, whose document gives the file name, size and SHA-256
  digest, then `export download --stream`, which writes the file's bytes, and
  nothing else, to standard output and its JSON document to standard error.
  The wrapper writes the stream with `umask 077` and exclusive create to a
  temporary file in its export directory (mode 0700, owned by the
  wrapper's account), checks the size and digest, hard-links it to its final
  name (which never overwrites) and removes the temporary name, and prints
  only the path, size and digest. A failed check deletes the temporary file,
  as do a failed download and an interruption (INT, TERM or HUP). The
  wrapper refuses to stream to a terminal. `export fetch` and
  `exports clean` are wrapper verbs outside the `pk-admin/1` document
  contract: `export fetch` prints `{"path", "size", "sha256"}` on success,
  and `exports clean` prints `{"removed"}`. The wrapper's own refusals print
  no JSON document, only a `pk-admin:` line on standard error: exit 1 when
  the export is not ready, 2 before anything is downloaded (a bad
  identifier, no `pgrep`, a file already fetched, an unusable export
  directory) and also when the final name appeared while the file
  downloaded, and 3 when the file does not match its size and digest. When
  the `export status` or `export download` run fails, its own `pk-admin/1`
  document (on standard output or standard error) and exit status are
  passed through, so a JSON document tells the two apart: exit 1 or 3 can
  come from either. The export
  directory is `--export-dir`, else
  `PK_ADMIN_EXPORT_DIR`, else `exports` in the
  [session directory](#session-file), which the wrapper creates; it is not
  under `<root>/reports`, the application's export store, whose web startup
  check requires mode 0700 exactly, so the access-control entry an
  operator account would need to reach a directory inside it would fail
  that check. The location is a default from PR 8b, pending Administrator
  confirmation. Synchronous exports (the Testing Families list, `--names` for
  chosen-Family tests) produce an export record and are fetched the same way.
- The command records the same audit event as the page download.
  `pk-admin exports clean` deletes the fetched files; the operator guide asks
  that they be deleted once used, as for every report export.
- Chosen-Family tests take ParishSoft Family DUIDs. The preview prints the
  DUIDs with their eligibility, without names; `--names` produces an export
  with the names (see [Testing sends](#testing-sends)).

## Action inventory

This is the parity ledger: every `admin:` URL name at the time of writing,
and the separate actions some pages carry, grouped by area. "Command" names
the planned command and its PR; "Permanent", "Pending" and "Deferred" are
exemptions. Each page's form without its trailing slash (#525, every
`…_slashless` name in `admin_urls/slashless.py`) is a permanent exemption:
it only redirects to its page, whose row covers it. Old Admin addresses are
not kept (#864). `test_admin_route_parity`
checks that every other ledger route is named here.

### Status and session routes

| URL names | Command or exemption |
| --- | --- |
| `index`, `background_counts` | `status` (PR 3a) |
| `presence`, `presence_count` | `status`, its `presence.count` (PR 3a; see below) |
| `campaign_root`, `mail_root`, `parish_root` | Permanent: a menu group's root URL, which only redirects to the group's first open entry; that entry covers it |
| `login`, `logout`, `session_status`, `session_renew` | Permanent: browser sign-in and session chrome; `login start`, `login wait`, `logout`, `whoami`, `sessions` and `commands` cover the automation side (PR 2) |
| `signed_in_sessions` (list and Sign out, new, #953) | Permanent: browser session chrome; the operator's offline recovery signs everyone out |
| `maintenance` | Permanent: the status page the access gate shows |
| `campaign_step_continue` ([#1404](https://github.com/epiphany40223/parishkit/issues/1404)) | Permanent: the browser [Campaign setup stepper](../admin-portal/spec.md#create-the-campaign)'s own progress (a step kept as is, then the next step page, or one Pages and emails item kept as is, then Pages and emails, #1404 PR 6b); the command line applies settings directly and has no stepper |
| `held_emails` ([#757](https://github.com/epiphany40223/parishkit/issues/757)) | Permanent: held-email decisions belong to a restore review (the `maintenance` page, also web-only) and its follow-up after release, each with a preview, a required note and an exact-count check; a command for them would be a new feature ([#1762](https://github.com/epiphany40223/parishkit/issues/1762)) |
| `automation_access`, `automation_approval`, `automation_sessions` (revoke) and `automation_notices` (acknowledgement) (new) | Permanent: these pages are the human side of the interface (PR 2); `sessions` takes the page's filter and sort for one's own sessions (#621) |
| `response_dashboard` ([#517](https://github.com/epiphany40223/parishkit/issues/517)), `response_dashboard_status` (the figures status the open page polls, [#1586](https://github.com/epiphany40223/parishkit/issues/1586)) | `report responses` with counts (PR 8c), and `report participation` for the statistics and daily table it absorbed from Participation ([#1537](https://github.com/epiphany40223/parishkit/issues/1537)) |

The inventory's `status presence` is folded into `status` as its
`presence.count`, because a word cannot be both a command and an area in
the subparser tree (default, pending Administrator confirmation). `status`
also carries the Administrator's count of unacknowledged automation
notices, as the dashboard shows them.

`schedule show` reads the current campaign, or the campaign `--campaign`
names. As on the Dates and mail schedules page, an unknown campaign, or no current
campaign, is `not_available`; a campaign that is not the current one, or
that background work holds while mail is sent, is `stale_version`. Its
`version` is the applied configuration's digest, the base a schedule change
(PR 4) is previewed against. Its `series` lists the campaign's remembered
reminder series, each with its rule and the reminders it holds.

Each schedule's `resolved` (at most five UTC send times, with `more` when
there are others) lists its next sends after the database's now, as does
each side of `schedule preview`, through the one from-now helper
(`schedule_evaluation.upcoming_slots`) that the mail review's shared
[schedule preview](../ui-conventions/spec.md#schedule-previews) uses
([#1129](https://github.com/epiphany40223/parishkit/issues/1129), ADM-04
slice 7c), so the page, `schedule show` and `schedule preview` agree. A
passed send is not listed. Before slice 7c they listed the first sends
from the campaign's start; the keys and their shape are unchanged. The
command line has no browser zone, so its sends are not grouped by day.

### Source refresh

| URL names | Command or exemption |
| --- | --- |
| `source_refresh` | `refresh start`, `refresh status` (PR 6a) |
| `campaign_load_status` (Load ParishSoft data's passive status while a new campaign awaits its load, [#1951](https://github.com/epiphany40223/parishkit/issues/1951)) | `refresh status` |
| `background_task_page`, `background_task_status` for the run | `task show --watch` (PR 3a) |

See [manual ParishSoft refresh](../admin-portal/spec.md#manual-parishsoft-refresh).

`refresh start [--request-key UUID]` (PR 6a) is the page's confirmation,
through the page's own `request_manual_refresh`. The page asks for no fresh
sign-in and no typed value, so it does not prompt. It admits as the page's
form post does (`CONFIGURE`, recording activity, so it needs a full-scope
session) and runs in the delivery pages' command scope
(`jobs.task_retries.command_scope`), whose work transaction the refresh
domain's own joins, so the command and `admin_cmd_refresh_start` commit
together; the event is recorded only for a new key. The key is the page's
`request_key`, so a key crosses between the page and the command line and a
repeat returns the original receipt (`command_id`, `request_id`,
`task_root_id`; follow the run with `task show --watch`). A new key while a
full refresh waits joins it, as on the page; while one runs, it queues one
full refresh to follow it. The key must be a version 4 UUID, as the page's
is. A key bound to another refresh
is `invalid`; another organization or scope, or none configured, is
`unavailable`, as the page answers 503. `refresh status` is the page's read
(`read_refresh_page`): `running`, `waiting` (a full refresh a request would
join), `lateness_minutes`, and `status`'s `source` facts without
`refreshed_at`, from the same projection (which gives `status` the
page's `late_minutes`, `resume_at` and `catching_up` too). It admits passively with
`CONFIGURE`, for any session, and records no event, as the page records
none.

### Schedules and configuration

| URL names | Command or exemption |
| --- | --- |
| `schedule_settings`, `schedule_new`, `schedule_edit`, `schedule_delete`, `schedule_suggested` | `schedule show` (PR 3a); `schedule preview`, `schedule confirm` (PR 4): a change document adds, changes or deletes the same schedules (the campaign wizard's suggested schedules, #1404 PR 6a, are three ordinary schedules a change document adds). Its `series` entries (#469) edit or delete a remembered reminder series; Edit scheduled email offers the same "this and following" and "the whole series" for a time, email or new rule (Change the repeat, #1808), and its Delete deletes a series (#1656) |
| `schedule_calendar` | `schedule show` (PR 3a): the read-only Campaign calendar (#469) draws the saved schedules and campaign dates that `schedule show` lists |
| `schedule_repeat_dates` | `schedule preview`: the repeat rules' no-save live date list ([#2092](https://github.com/epiphany40223/parishkit/issues/2092)) draws the dates a page's unsaved rule gives; `schedule preview` reviews a repeat's reminders |
| `campaign_end_date_check` | `schedule preview` (PR 4): Campaign settings' no-save live check of a live campaign's end date answers what a preview of that end date would refuse |
| `campaign_work_status` | `campaign show` ([#1619](https://github.com/epiphany40223/parishkit/issues/1619)): the passive campaign work status that Campaign settings and Home poll while campaign work holds changes; `campaign show` reports the same locks, each with its reason |
| `configuration_request` | `config request show --watch` (PR 4); `config request cancel` ([#944](https://github.com/epiphany40223/parishkit/pull/944)), an operator recovery with no page button |
| `campaign_settings`, `campaign_create`, `campaign_clone` | `campaign show`, `campaign preview`, `campaign confirm` ([#463](https://github.com/epiphany40223/parishkit/issues/463)), Campaign settings' read, Review and Apply, a live campaign's Ministries included (#1119); `campaign create-preview`, `campaign create` ([#1899](https://github.com/epiphany40223/parishkit/issues/1899)), [Create the campaign](../admin-portal/spec.md#create-the-campaign)'s Review and Apply for the first campaign (#142); `campaign_clone` is deferred on #145: until then creating or copying a campaign is refused, except the first campaign ([navigation rule 10](../ui-conventions/spec.md#navigation-rules)), and Copy campaign refuses every request before reading anything, so a command could only repeat that refusal. Commands that go through `confirm` and `_target`, or call `refuse_campaign_creation`, get the same refusal as the pages; `privileged_actions.configuration_request` has no such check |
| `campaign_create_families` | `campaign create-preview` prints the same two counts: Create the campaign's passive count preview of its [Families in this campaign](../admin-portal/spec.md#families-in-this-campaign) choice (#1393) |
| `share_settings` | `campaign shares`, `campaign shares-preview`, `campaign shares-confirm` ([#463](https://github.com/epiphany40223/parishkit/issues/463)), Share options' read, Review and Apply |
| `reminder_workgroup` (its review and apply, #750) | `workgroup show`, `workgroup preview`, `workgroup confirm` ([#463](https://github.com/epiphany40223/parishkit/issues/463)) |
| `content_catalog`, `content_edit`, `content_revision`, `content_delete`, `content_history`, `content_history_revision`, `content_plain_text` | `content list`, `content show`, `content history`, `content preview` (the editor's Preview changes, the Delete and the plain-text preview), `content confirm` (the review dialog's Apply and the Delete's) ([#463](https://github.com/epiphany40223/parishkit/issues/463), [#1873](https://github.com/epiphany40223/parishkit/issues/1873)) |
| `parish_settings`, `ministries` | `parish show`, `parish preview`, `parish confirm`, `ministries list` ([#463](https://github.com/epiphany40223/parishkit/issues/463)); Ministries changes nothing since [#1267](https://github.com/epiphany40223/parishkit/issues/1267). Its Leaders tabs ([#2418](https://github.com/epiphany40223/parishkit/issues/2418)) are `ministries leaders [--by-ministry]` ([#2523](https://github.com/epiphany40223/parishkit/issues/2523)) |
| `ministry_leaders_status` (the Ministries page's Leaders tabs' passive status, [#2418](https://github.com/epiphany40223/parishkit/issues/2418)) | `ministries leaders` ([#2523](https://github.com/epiphany40223/parishkit/issues/2523)) |
| `ministry_leaders_export` (the Leaders tabs' CSV and XLSX downloads, [#2523](https://github.com/epiphany40223/parishkit/issues/2523)) | `ministries leaders [--by-ministry]`, which prints the same rows; a script makes its own file from them |
| `hosted_files`, `hosted_file_delete`, `hosted_file_rename` | `files list`, `files delete`, `files rename` ([#463](https://github.com/epiphany40223/parishkit/issues/463)) |
| `artwork_settings` (its upload and removal reviews, #750) | `artwork show`, `artwork remove-preview`, `artwork remove` ([#463](https://github.com/epiphany40223/parishkit/issues/463)); uploads are `artwork_upload`'s, below |
| `branding_settings` (its upload, review dialog and **Apply**, #750) | `branding show`, `branding preview`, `branding confirm` ([#1865](https://github.com/epiphany40223/parishkit/issues/1865)); the preview takes the image on standard input |
| `hosted_file_upload`, `artwork_upload` | Pending: file uploads; a later PR may accept the file on standard input, as `branding preview` does |
| `branding_asset` | Permanent: image previews and bytes for the browser |

Every configuration change still becomes a configuration request that the
configuration installer applies; the command reports the request outcome as
the page's request status does. See
[campaign configuration](../admin-portal/spec.md#campaign-configuration).

`schedule preview` and `schedule confirm` take `--campaign` as
`schedule show` does. The Dates and mail schedules page is not a privileged
action and asks for no typed value, so neither command is fresh-gated or prompts, and neither
waits for PR 5. `schedule preview` admits as the page's form post does,
recording activity, so it needs a full-scope session although it changes
nothing. It takes `--expected-version` (the `version` of `schedule show`,
the page's hidden base digest) and `--changes`, a JSON change document bound
to the page's own forms. Unlike the page, which takes send dates and times in
the browser's time zone ([#558](https://github.com/epiphany40223/parishkit/issues/558)),
the document's `date`, `time` and `weekday` are campaign-local wall-clock
values, as a schedule saves them; when the same document changes
`window.timezone`, they are in the proposed zone, and a saved schedule the
document leaves alone keeps its wall-clock time in that zone. A saved schedule named by `id` keeps what the
document leaves out, `delete` removes it, an entry without `id` adds one,
and saved schedules it does not name stay unchanged. Report emails are not
schedules of these commands: `pk-admin report-email` reviews and applies
them, including a report's `comparison` block and a single send's `skip`
([#1786](https://github.com/epiphany40223/parishkit/issues/1786),
[report emails command line](../report-emails/spec.md#command-line)), and
`schedule show` and `schedule preview` no longer list them. A `repeat` entry
([#469](https://github.com/epiphany40223/parishkit/issues/469)) takes a
repeat rule, a `time` and a `template_version` and adds one ordinary
reminder per date the rule gives, expanded by the server's copy of the
page's rules (see
[New and Edit scheduled email](../admin-portal/spec.md#new-and-edit-scheduled-email)),
as if the document listed each one. Unlike the page's panel, which leaves
out the dates that do not fit, the command adds every date, so a date the
forms refuse refuses the whole change and is named by its date
(`schedules.new<n>.<YYYY-MM-DD>.<field>`), while a conflict between
schedules is the form set's plain `schedules` error. A rule that gives no
dates or more than 30, or that would skip a month without its day of the
month (named in the error), is `invalid`. The rule is not saved unless the
entry also has `"remember": true` (any other value is `invalid`): then the
same signed preview adds one remembered reminder series
([#469](https://github.com/epiphany40223/parishkit/issues/469)) holding
exactly the reminders that repeat adds, which the preview lists as `series`
and `schedule show` lists afterwards. Delivery never reads a series, so the
reminders are planned and sent as they would be without it. Only a
configuration in the users form can hold a series; elsewhere remembering is
`invalid` with a plain `window` message. A `series` entry
([#469](https://github.com/epiphany40223/parishkit/issues/469)) edits a
remembered series: `"scope": "following"` with `from` (one of its
reminders) is "this and following", and `"scope": "series"` is "the whole
series", "this and following" from its first reminder that has not sent;
either may give a new `repeat` rule, `time` and `template_version`.
`{"series": ..., "delete": true}` removes the series' unsent reminders and
the series record; reminders that sent stay as ordinary reminders. From the
cut date (the `from` reminder's date) the series keeps its earlier
reminders under a rule that ends the day before (it is replaced in place
when none stay), and a new series holds the reminders from the cut date:
the new rule's dates, or the members' own dates without one. A member whose
date, time and email are unchanged stays as it is (same id, revision and
prepared work); any other member from the cut date is removed and its date
added again. The whole series may start at a reminder whose time has passed
without any work yet (a "missed" one); if the edit changes its time or
email it is added again on its past date, so it is due at once and may send
right after confirm, exactly as editing that reminder alone on the page
does. An edit that gives a `repeat` rule yielding the same reminders still
saves the new rule; one with no `repeat` and the same reminders changes
nothing. The planning is the pure `accounts.series_edits.plan`, which
Edit scheduled email shares, and its reminders and series records go
through the same `schedule_changes.build_preview`, forms, signed preview
and confirmation, so an in-flight or unknown send still blocks. An unknown
series, a `from` outside it, a reminder from the cut date that has sent or
is being prepared, a new rule that starts before the cut date while earlier
reminders stay, a rule a `repeat` entry would refuse, a series named twice,
or a series whose reminders the same document also names one by one is
`invalid` on the entry (`schedules.new<n>`). The preview lists each
existing series it updates or removes as `series_changes` (`id`,
`operation`, and an update's new `rule` and `schedules`). A series edit
adds and removes ordinary reminders only; delivery never reads a series,
and no Family code, link or credential changes. For a live campaign
the document's `window` may change `end_date` alone, as the page allows
([#912](https://github.com/epiphany40223/parishkit/issues/912)), and
`schedule confirm` binds its exceptional end-edit intent and records
`campaign_end_date_requested` exactly as the page's confirmation does. A
schedule's `time`
takes every form the page's
[time entry](../ui-conventions/spec.md#time-entry) accepts, through the same
form field and parser. The page's form errors
are `invalid` with `error.fields`, each with its field identifier, its
`ErrorCode` (`required` or `invalid`) and the page's message. The document's
format, the
`--expected-version` requirement and the full scope are defaults, pending
Administrator confirmation; the
[operator guide](../../../guides/stewardship-admin-automation.md#schedule-changes)
shows the format. `schedule confirm` records `admin_cmd_schedule_confirm`
in the request's own durable transaction, only when it creates the request;
a repeated confirmation returns the original request and records nothing.
It checks the previewed send times again as the page's Apply does
([New and Edit scheduled email](../admin-portal/spec.md#new-and-edit-scheduled-email),
[#1464](https://github.com/epiphany40223/parishkit/issues/1464)): one that
was ahead at preview and has since passed is `stale_version`, and nothing
changes; preview again with a later time. A missed reminder a series edit
adds again on its past date was already past at preview, so it is not
refused. Its configuration checks before intake are `unavailable` during a restore
review or an activating change, as for `schedule preview`. A database error
once the request row is written is `outcome_unknown`, never `unavailable`,
because it may have struck the commit; one before that rolled back and is
`unavailable`. An `outcome_unknown` document carries `error.request_id`,
the request's id, which is fixed before intake, so the operator can read it
with `config request show` or repeat the confirmation within the token's
fifteen minutes. A schedule change
is in no row of the [notifications](#notifications) table, so it creates
no automation notice. `config request show REQUEST_ID` reads only the
approving Administrator's own requests, as the page does; any other is
`not_available`, and, like the page, it records no view event.

`config request cancel REQUEST_ID --reason TEXT`
([#944](https://github.com/epiphany40223/parishkit/pull/944)) is the
operator's way out of a live end-date change stuck before it applied. It
needs a full-scope session and prompts, but the host wrapper answers it only
with `--yes`, since `config request show` shares its first two words; it
finds only a
request with a bound `edit_end` intent (any other is `not_available`). In
one durable transaction it records the
[abort journal](../data/spec.md#parish-and-integrations) with the reason and
the current Administrator, and `admin_cmd_config_request_cancel`; the
configuration installer then restores the previous YAML and records the
request as failed (`invalid_candidate`) before anything else. A change still
`staged` is cancelled outright, but only by the Administrator who made it;
another's, or one that applied or failed, is `stale_version`. Repeating the
same cancellation returns `cancelled: false` and records nothing; one with a
different reason, while the first is still being restored, is
`stale_version`, since the journal is immutable. Like every
command it admits only while the YAML and database agree, so it serves a
change stuck before its YAML switch; a refusal after the switch is the
installer's own, journaled automatically.

The command cannot rescue a change stuck in `validating` before its
candidate was prepared, such as one whose every installer pass fails in
validation before preparation. The journal requires a prepared candidate,
and no other cancellation path exists, so the command answers `invalid`
with a `request` field message saying that nothing was prepared and that the
configuration installer's log says what stops it. Nothing was written that
needs undoing; once the operator fixes that failure, the installer's next
pass applies the change or refuses it in preflight.

`files list` is the Hosted files page's library, through the page's own
pieces (`hosted_file_views._rows` over the library in placeholder-name
order): Administrators only (`CONFIGURE`), as the page, admitted passively
so any session scope reads, with no event, as the page's GET records none.
It prints the library's `count`, `total_bytes`, `max_files` and
`max_bytes`, and each file sorted by placeholder name, with its id, name,
placeholder, image tag, type, pixel size, size, public link, Missing flag
and uses (`source` and the page's description). Hosted files are public by
design, so the link is printed as the page shows it; that and the field
names are defaults, pending Administrator confirmation. A configuration
refusal, such as no media root, is `unavailable`. The
[operator guide](../../../guides/stewardship-admin-automation.md#hosted-files)
lists the fields.

`files delete FILE_ID [FILE_ID ...]` and `files rename FILE_ID --slug NAME`
are the page's row actions (#947), through its own
`hosted_file_uses.delete_many` and `rename`, admitted as the page's POST
(`CONFIGURE`, recording activity), so they need a full-scope session. The
page's action is not privileged, so neither is fresh-gated and neither
creates an automation notice. `files delete` takes one to 100 distinct
IDs, refuses before its prompt any that is in use (the page offers Delete
only for unused files), prompts because a deletion cannot be undone, and
deletes all or none; an ID with no file left is `already_deleted`, as on
the page, so a repeat is safe. `files rename` does not prompt, as the page
does not. A file in use, or a name that is not valid or is taken, is
`invalid` with `error.fields` in the page's words; a missing file is
`not_available` for `files rename`; a busy library lock or storage problem
is `unavailable`. Each records the page's events (`hosted_file_deleted`
per file, `hosted_file_slug_changed`) and its own `admin_cmd_files_delete`
or `admin_cmd_files_rename` in one transaction, only when something
changed. No fresh gate and the in-use refusal as `invalid` are defaults,
pending Administrator confirmation.

`content list` is the Pages and emails page's list, through the page's
own pieces (`content_views._campaign` over `campaign_views._state`, then
`catalog_entries`), and `content history [--revision ID]` the Content
history page, through the page's own `content_history.retained_content`.
Both are Administrators only (`CONFIGURE`), as the pages, admitted
passively so any session scope reads, with no event, as the pages' GETs
record none. Both read the current campaign, as the pages do; none is
`not_available`. `content list` prints the applied configuration's
`version` (the base a content change is previewed against) and, in the
page's order, each Family page's slot, name, text state (`empty`,
`default` or `edited`) and re-save notice, and each mail type's emails
with their id, subject, excerpt, the schedules that send them, whether
they can be deleted, text state and re-save notice. As on the page,
background work holding the campaign is `stale_version`. `content
history` prints the campaign's state and retained configuration version
and each retained page and email (id, kind, slot, name, subject); with
`--revision`, that revision's fictional sample (`subject`, `html`,
`text`), as the page shows it, or `not_available` for an ID the campaign
did not retain. Content is the campaign's own text, never a Family's. A
configuration refusal is `unavailable`. The
[operator guide](../../../guides/stewardship-admin-automation.md#pages-and-emails)
lists the fields.

`artwork show` is the read of Campaign images, through the page's own
pieces: the current-campaign check (`artwork_views._campaign`), the
current images (`artwork_views.current_images`) and the upload
availability check (`artwork_views.unavailable`). It
is Administrators only (`CONFIGURE`), admitted passively so any session
scope reads, records no event, and prints the applied configuration's
`version`. It prints the current `campaign_id` and every slot in the
page's order, each with its label, the page's reason it cannot take an
upload (or null) and its current image's stored facts (or null; a slot
whose asset row is missing is null, as the page draws it empty). No
current campaign is `not_available`; an archived current campaign still
reads, on the page and the command line alike. The images are the
campaign's own artwork, never a Family's. The
[operator guide](../../../guides/stewardship-admin-automation.md#campaign-images)
lists the fields.

`content show {page,email} SLOT [--revision ID] [--default]` is the
content editor as it opens, through the page's own lookup
(`content_views.editor_content`) under the same campaign check, admission
and recheck as `content list`, with no event, as the editor's GET records
none. The slots are `content list`'s; as on the page, `email SLOT` without
`--revision` is the confirmation email's single text (with any retired
closing note folded in) or, for another mail type, the editor's new empty
email. It prints the applied configuration's `version`, the slot's name,
the saved record's id, the saved text's state and re-save notice, and
`content`: the `subject`, `html` and `text` the editor opens with its
"Generate plain text from HTML" and campaign banner choices (each null
where the editor has no such field), or null for an empty slot. With
`--default`, `content` is the slot's default as an editor save would store
it (`content_forms.default_values`), the page's "start from the default
text", which changes nothing. An unknown or hidden slot, `--revision` on a
page, or a revision the campaign does not hold is `not_available`, as the
editor answers not found. The editor's live plain-text preview
(`content_plain_text`) previews typed HTML, not saved text, so it belongs
with `content preview`, below. The positional kind and slot, the field
names and moving the plain-text preview to `content preview` are defaults,
pending Administrator confirmation.

`content preview --delete ID … --expected-version …` and `content confirm
--token …` are the email tables' **Delete** (#879) split into a preview
verb and a confirm verb, as `schedule preview` and `schedule confirm`
split a schedule's Delete (#878): the page builds and signs the removal
and records it at once after its confirmation dialog. The preview admits
as the page's Delete post does (`CONFIGURE`, recording activity) and, in
the page's work transaction, reads the page's pinned state and campaign
check (`content_views._content_campaign`), checks the version (another is
`stale_version`) and builds the page's own removal
(`content_delete_views.review_deletion`). As on the page, `--delete`
names one or more `content list` email revisions (invitation or
reminder), each once; an email that cannot be deleted (the
confirmation email, one a schedule still sends, an unknown id), a
repeated id, or a configuration the removal would make invalid is
`invalid` at `delete` with the page's words; background work holding the
campaign is `stale_version`; an archived campaign, or none,
`not_available`. It prints `action` (`delete`), `version`,
`campaign_id`, `deleting` (each email's `id`, `slot` and `subject`) and
`preview.token`, signed with the page's delete salt, and records nothing.
`content preview --html …` is the editors' live plain-text preview,
through the page's own `content_views.plain_text`: it admits passively
(renewing nothing, as the page's read-only check), reads no campaign and
prints `action` (`plain_text`) and `plain_text` (`html`, `text`,
`removed`), as the page's JSON answer. `content confirm` records the
configuration request as the page's Delete does, through
`admin_editing.confirm_intent` with the page's delete salt for the current
campaign and scope (`campaign_views._scope`), with
`admin_cmd_content_confirm` in the request's own transaction; a repeat
returns the original request. Both need a full-scope session; neither is
fresh-gated nor prompts, as the page's action is not privileged and the
reviewed token replaces its dialog. Each checks the role first
(#1341). The two modes, `--delete` repeated for several emails, no prompt,
the `deleting` and `plain_text` fields, the plain-text mode needing a
full-scope session and the command-only event are defaults, pending
Administrator confirmation.

`content preview --edit {page,email} SLOT [--revision ID]
--expected-version … -` and `content confirm --edit {page,email} SLOT
[--revision ID] --token …` are the content editor's **Preview changes**
and its review dialog's **Apply** (#750, #1873), outside the campaign
wizard. The page or email is named as for `content show`. A page or email
has several multi-line fields and the wrapper forwards standard input only
once, so the fields come as one JSON object on standard input after the
preamble: `subject`, `html`, `text` (strings), `generate_text`,
`show_banner` and `clear` (booleans). An absent field keeps the editor's
own value as it opens (`content show`), except that with
`generate_text` true an absent `text` is the generated one, as the editor
fills it; with `clear` true the content fields are greyed and not sent on
the page, so giving one is `invalid`. A field the editor does not show
(`subject`, `text` or `generate_text` on a page, `show_banner` where the
banner choice does not apply), an unknown name or a wrong type is
`invalid` at `content.<name>`. The preview admits as the editor's post
does (`CONFIGURE`, recording activity), then, in the editor's work
transaction, reads the page's pinned state and campaign check
(`content_views._content_campaign`) and the editor's lookup
(`editor_content`), checks the version (another is `stale_version`),
binds the page's own `ContentForm` (with its Remove rule: the subject is
not required while `clear` is set) and builds the change through the
page's own `content_views.review_change` (`revision_patch`,
`build_candidate` and `sign_preview` with the editor's salt,
`preview_salt`). The form's refusals are `invalid` at `content.<field>`
(or `content`) with the page's words; no change is `invalid` at `content`
("No content has changed."); removing an email a schedule still sends is
`invalid` at `content.clear` with the page's fix; background work holding
the campaign is `stale_version`; an archived campaign, none, or an unknown
slot or revision `not_available`. It prints `action` (`edit`), `version`,
`campaign_id`, `edit` (`kind`, `slot`, `revision_id`, `name`, the
fictional sample's `before` and `after`, each `subject`, `html` and `text`
or null, and `schedules`, the saved schedules the new text switches, in
sending order, each `id`, `kind`, `name` (as Dates and mail schedules names
it), `subject`, `due_at` (null for a recurring digest), `sent`, true for
one that already sent, which the review dialog lists apart, and `stopped`,
true for one whose send is stopped and stays stopped, which the review
dialog lists under Stays stopped, #2553) and
`preview.token`, and records nothing, as the editor's Preview
changes records nothing. `content confirm --edit` is the dialog's Apply:
`confirm_intent` with the editor's salt for the same page or email and the
page's scope (`campaign_views._scope`), with one
`admin_cmd_content_confirm` in the request's own transaction; a repeat
returns the original request. A token for another page or email, or the
Delete's, is `invalid`. As for the Delete, both need a full-scope session,
neither is fresh-gated nor prompts, and the role is checked before
standard input is read. The campaign wizard's direct save (#1404 PR 4b)
stays on the page: outside the wizard the reviewed change is the same.
The JSON object on standard input, `--edit` on both verbs, the `edit`
field and reusing `admin_cmd_content_confirm` are defaults, pending
Administrator confirmation.

`artwork remove-preview SLOT --expected-version …` and `artwork remove
SLOT --token …` are the page's **Remove this image** and its review
dialog's **Apply** (#750), as `parish preview` and `parish confirm` are Parish
settings' Review and Apply. The preview admits as the page does
(`CONFIGURE`, recording activity) and, in one read snapshot, checks the
version (another is `stale_version`) and builds the page's own removal
review (`artwork_views.review_removal`): a slot with no image is
`not_available`, as the page refuses it, and a resulting document the
configuration refuses is `invalid`. A slot whose upload is unavailable can
still be removed, as on the page. It prints `version`, `campaign_id`,
`slot`, `name`, `image` (as `artwork show` prints it) and `preview.token`,
the page's own signed binding; it records nothing, as the page's review
records nothing. `artwork remove` records the configuration request as
the page's Apply does, through `admin_editing.confirm_intent` with the
page's salt (bound to the current campaign and the slot, so another slot's
token is `invalid`) and removal scope, with `admin_cmd_artwork_remove` in
the request's own transaction; a repeat returns the original request.
Both need a full-scope session, as the page's requests record activity;
neither is fresh-gated nor prompts, as the page's action is not privileged
and shows no confirmation dialog: the reviewed token is the confirmation,
and a removal deletes nothing (the image stays in the activated
configurations' history). The command shapes are defaults, pending
Administrator confirmation.

`branding preview - [--size SIZE] --expected-version …` and `branding
confirm --bundle ID --token …` are Parish logos' upload with its review
dialog and the dialog's **Apply** (#750, #1062,
[#1865](https://github.com/epiphany40223/parishkit/issues/1865)), as
`parish preview` and `parish confirm` are Parish settings' Review and
Apply. The preview reads one image from standard input after the preamble
(at most the page's 5 MB; the wrapper forwards it for the `-` input, as
for `history preview -`) and admits as the page's upload does
(`CONFIGURE`, recording activity). It binds the image to the page's own
form (`branding_views.LogoUploadForm`): without `--size` it is Basic, one
image made into all four sizes; `--size favicon|icon|menu|large` is
Advanced for that one size, the others keeping their current images, as
on the page (one size per run, as standard input carries one file). It
stages the sizes through the page's own `branding_views.stage_upload`
(`branding_staging.stage_branding`), with `admin_cmd_branding_preview` in
the transaction that makes them ready (so the event means the logos were
staged; a later review refusal is logged as the command's refusal), then, as the page's dialog does,
reads the staged upload before the configuration and builds the page's own
review (`branding_views._review`). The form's refusals (an image too
large, unsupported or animated, a size outside its rules) are `invalid`
at `branding.logo` or `branding.<size>` with the page's words; another
version is `stale_version`, before anything is staged; settings that
changed between staging and review are `stale_version` too; media storage
that cannot be used is `unavailable`. A refusal after staging leaves only
an unapplied upload, which expires within a day as the page's do, so a
new preview is always safe. It prints `version`, `bundle` (the staged
upload), `mode` (`basic` or `advanced`), `logos` (each size in the page's
order with its label, the staged image's stored facts and `changed`,
whether this upload changes it) and `preview.token`, the page's own signed
binding (its salt, bound to the bundle); never image bytes. `branding
confirm` records the configuration request as the dialog's Apply does,
through `admin_editing.confirm_intent` with the page's salt and staged-upload
scope (`branding_views._scope`), with `admin_cmd_branding_confirm` in the
request's own transaction; a repeat returns the original request. Another
bundle's token is `invalid`. Staged logos belong to the sign-in that
uploaded them (`branding_staging.sign_in`, recorded as the bundle's
`session_id`): in the browser that is the portal session, and on the
command line it is the automation session, not the short-lived command
session of one run (see [Command sessions](#command-sessions)), so
`branding confirm` applies what the same automation session's `branding
preview` staged for the upload's whole day, even after the maintenance
task has removed the preview's command session. Logos staged in the browser or by another automation
session, even the same Administrator's, are `not_available`, as the page
refuses another sign-in's upload; expired ones are `stale_version`. Both
need a full-scope session; neither is fresh-gated nor prompts, as the
page's upload and Apply are not privileged and show no confirmation
dialog: the reviewed token is the confirmation. The command shapes,
`--size` and one size per run are defaults, pending Administrator
confirmation. The
[operator guide](../../../guides/stewardship-admin-automation.md#parish-logos)
lists the fields.

`workgroup show`, `workgroup preview (--name … | --clear)
--expected-version …` and `workgroup confirm --token …` are the
No-reminders WorkGroup page (#861): its read, Review and in-place Apply
(#750), as `parish show`, `parish preview` and `parish confirm` are
Parish settings'. All three act on the current campaign through the
page's own campaign check (none is `not_available`). `workgroup show` is
Administrators only (`CONFIGURE`), admitted passively so any session
scope reads, with no event, as the page's GET records none; it prints
the applied configuration's `version`, the `campaign_id`, the WorkGroup
`name` (null when the setting is off) and the page's **Now** panel as a
closed `state` (`off`, `pending` until a refresh reads that name,
`missing` when the newest refresh found no such Family WorkGroup, or
`found`) with `families`, the number of Families the refresh found when
`found`, and `excluding`, the number of Families Reminders skip now
(`source.workgroups.applied_evidence`), with `excluding_from`, the
WorkGroup that set was read from when it is not `name` (else null, and
always null for a set kept from a refresh that did not find its
WorkGroup), never a Family's DUID or name. `workgroup preview` admits as
the page's Review post does (recording activity) and, in one read
snapshot, binds the name to the page's form (`WorkGroupForm`: a name it
refuses is `invalid` at `name`), checks the version (another is
`stale_version`) and builds the page's own review
(`reminder_workgroup_views.review_change`): no change is `invalid`, as
the page refuses it in place. It prints `version`, `campaign_id`,
`before`, `after` (null for off) and `preview.token`, the page's own
signed binding (its salt, bound to the campaign), so a token from either
channel confirms on the other; it records nothing. `workgroup confirm`
records the configuration request as the page's Apply does, through
`admin_editing.confirm_intent` with the page's salt and scope, with
`admin_cmd_workgroup_confirm` in the request's own transaction; a repeat
returns the original request. The preview and confirm need a full-scope
session; none is fresh-gated or prompts, as the page's action is not privileged and shows no confirmation dialog: the reviewed token is the
confirmation. A `--name` that is blank once trimmed is `invalid` before
anything else (turning the exclusion off takes `--clear`), so an unset
shell variable cannot silently clear it. Once the change is applied,
`--clear` stops every exclusion at once; the Families the newest refresh
found in the previous WorkGroup are still excluded until a refresh reads
the new name (`source.workgroups.applied_evidence`, #1305), so `state` is
`pending` while `excluding` counts them; and a name ParishSoft does not
have keeps the earlier set until a refresh finds it, on the page as on
the command line. The command names, `--name`/`--clear` and the `state`
codes are defaults, pending Administrator confirmation. The
[operator guide](../../../guides/stewardship-admin-automation.md#no-reminders-workgroup)
lists the fields.

`campaign show`, `campaign preview --changes … --expected-version …` and
`campaign confirm --token …` are Campaign settings (#1119): its read, its
one Review and its Apply, as `parish show`, `parish preview` and `parish
confirm` are Parish settings'. All three act on the current campaign, as
the page's address names no other (none is `not_available`), through the
page's own pinned state, campaign guards, openness and form
(`campaign_views._state`, `_target`, `_openness`, `_settings_form`).
`campaign show` is Administrators only (`CONFIGURE`), admitted passively
so any session scope reads, with no event; it prints `version`,
`campaign_id`, `state`, `editable` (the whole draft is open), `open` (the
fields that can change now) and `settings`, each form field's saved value.
`campaign preview` admits as the page's Review post does (recording
activity) and, in the page's work transaction, binds the change document
(`{"campaign": {...}}`, keyed by the form's field names; omitted fields
keep their saved values, and only the open fields are posted, as the page
posts no disabled field) to the page's form and runs the page's
`review_settings`. A document field that is locked now and differs from
its saved value (an unticked locked module box included, which a bound
form would silently drop) is refused first with the page's own lock
refusal (`campaign_views.locked_refusal`), `stale_version`, as is another
version; the form's field errors (at
`campaign.<field>`), no change, Ministries with another change, mail being
sent now and a candidate the configuration refuses are `invalid`. A
draft's dates-only change while it has mail schedules, which the page
sends to Dates and mail schedules, is `invalid` naming `schedule preview`.
It prints `kind` (`settings`, `end_date` or `ministries`), the stored
`changes`, `replanned` (an end date's re-planned schedule ids),
`ministries` (a Ministries review's additions and removals with their
counts, and `open_forms`), `notes` and `preview.token`, the page's own
signed binding, so a token from either channel confirms on the other; it
records nothing. `campaign confirm` records the configuration request as
the page's Apply does, through `admin_editing.confirm_intent` with the
salt, scope and companion the page's `confirm_route` picks: an end-date
token as Dates and mail schedules confirms it (binding its exceptional
intent and recording `campaign_end_date_requested`, and refusing an
archived campaign as the page does), a Ministries token with the page's
`campaign_ministries_requested`, anything else as an ordinary settings
change; it adds `admin_cmd_campaign_confirm` in the request's own
transaction, and a repeat returns the original request. The preview and
confirm need a full-scope session; neither is fresh-gated or prompts, as
the page's action is not privileged and its Apply is the reviewed token.
The inventory's placeholder `campaign ministries` folded into `campaign
preview` when #1119 made the page one editor. The document shape and
`kind` are defaults, pending Administrator confirmation. The
[operator guide](../../../guides/stewardship-admin-automation.md#campaign-settings)
lists the fields.

`campaign create-preview --changes … --expected-version …` and `campaign
create --token …` are [Create the campaign](../admin-portal/spec.md#create-the-campaign)'s
Review and its review dialog's Apply (#1899): they add the deployment's
first campaign, and nothing else, through the page's own pieces
(`campaign_create_views._admitted`, `_scope`, `creation_form`,
`creation_review` and `SALT`). Both are Administrators only (`CONFIGURE`)
and need a full-scope session; neither is fresh-gated or prompts, as the
page asks for no recent sign-in and its Apply is the reviewed token.
`campaign create-preview` admits as the page's Review post does (recording
activity) and, in the page's work transaction, checks the page's
admission first: once any campaign exists, or while the system is not in
Testing mode, no ParishSoft data is loaded or background campaign work
holds the configuration, it is `not_available` (the page's 409 is no
stale version: no newer version admits it).
It then binds the change document (`{"campaign": {...}}`, `campaign
preview`'s shape and field names) to the page's form. A field the
document leaves out takes the value the page's form opens with (the
parish's time zone, Census and Additional information ticked, the
default Ministry leader roles, everything else blank), so the document
must name at least the name and dates. The form's field errors are
`invalid` at `campaign.<field>`, a candidate the configuration refuses
is `invalid`, and another version is `stale_version`. It prints
`version`, `settings` (every field as posted, in `campaign show`'s
shape), `content` (the number of default pages and emails the campaign
starts with) and `preview.token`, the page's own signed binding, so a
token from either channel confirms on the other; it records nothing.
`campaign create` records the configuration request as the dialog's
Apply does, through `admin_editing.confirm_intent` with the page's salt,
`_scope` (admission rechecked under the work lock; refused as
`not_available`) and `first_campaign`; it adds `admin_cmd_campaign_create`
in the request's own transaction, and a repeat returns the original
request, even once the campaign exists, as on the page. It prints
`created` and `request`; once the request is applied, `refresh start`
loads the campaign's Families, as the page's status offers. The command
names and the document shape are defaults, pending Administrator
confirmation. The
[operator guide](../../../guides/stewardship-admin-automation.md#create-the-campaign)
lists the fields. The document also takes the campaign's Families rule, `campaign_families`, and the preview prints its counts, as [Families in this campaign](../admin-portal/spec.md#families-in-this-campaign) says (#1393): `campaign create-preview` takes it as `campaign_families` in the stored shapes (left out: Active parishioners) and prints `families` (the rule, its description, `matching` and `emailable`); `campaign show` prints `families` (the rule, null for the legacy rule, and its description); `campaign preview` refuses any change to it as `invalid` at `campaign.campaign_families`.

`parish show`, `ministries list`, `branding show` and `campaign shares
[--campaign ID]` are the reads of Parish settings, Ministries, Parish
logos and Share options, through the pages' own pieces: the profile the
parish editor fills (`parish_views._profile` and its defaults), the
Ministry catalog (`ministry_views._state`), the logos the logo page draws
(`branding_slots.current_assets`, printed in slot order; a slot whose
asset row is missing is left out, as on the page), and the campaign state and
target check of the option editor (`campaign_views._state` and
`_target`). All four are Administrators only (`CONFIGURE`), admitted
passively so any session scope reads, with no event, as the pages' GETs
record none, and each prints the applied configuration's `version`, the
base a later change is previewed against. `ministries list` prints every
catalog row (`duid`, `name`, `included`; no `active` since #1267) in the page's order
rather than one page of the table; no promoted catalog for the configured
organization is `unavailable`, as the page answers 503. `campaign shares`
defaults to the current campaign (none, or an unknown campaign, is
`not_available`) and prints the page's `editable` check with the options
(each `id`, `name`, `short_name`, empty when unset, and `free_text`);
the page edits an unlocked draft's options and only a locked campaign's
short labels ([#1569](https://github.com/epiphany40223/parishkit/issues/1569)),
and `campaign shares` reads a locked or live campaign too, with `editable`
false and `short_names_editable` saying whether its short labels can
change. The values are the
parish's and the campaign's own, never a Family's. The
[operator guide](../../../guides/stewardship-admin-automation.md#parish-ministry-logo-and-share-option-settings)
lists the fields.

`ministries leaders [--by-ministry]` prints the Ministries page's
[Leaders tabs](../admin-portal/spec.md#ministry-leaders-tabs)
([#2523](https://github.com/epiphany40223/parishkit/issues/2523)): the rows
of Leaders, or with `--by-ministry` of Leaders by Ministry, every row in the
table's default order, with the page's words for each leader's status. It
reads the leaders through the page's own functions and definer under the
command's own session (`ministry_leaders.read_leader_list`,
`ministry_views.tab_rows`), never a query of its own, so it cannot restate
who leads what. Like the tabs it needs `MANAGE_USERS` (Administrators only)
and is admitted passively, so any session scope reads; the definer records
`ministry_leaders_listed` by count, as for a tab, and a session it refuses is
`session_ended`. With no current campaign that asks about Ministries, where
the tabs say nobody leads one, it is `not_available` and no leader is read;
leaders that cannot be read are `unavailable`. Like the tabs it prints
leaders' and users' own names and addresses, which `users list` and `users
import-leaders` already print, never a Family's, and neither a Ministry DUID
nor open requests (Administrator, 2026-12-02). `--by-ministry` prints no
address, as Leaders by Ministry shows none.

Rejected: a separate query for the command, which could drift from the
page.

`parish preview --expected-version … --changes …` and
`parish confirm --token …` change the parish profile as `schedule
preview` and `schedule confirm` change schedules, through the page's own
form (`parish_views.ParishForm`), review (`parish_views.review_change`)
and signed preview, so a token from either channel confirms on the other.
The change document has the shape of `parish show`'s `parish` member,
`{"parish": {...}}`, with any non-empty subset of its fields; a field it
leaves out keeps its applied value, and a null `online_giving_url` removes
the giving link; any other null, or a blank `date_format` (which the
page's form reads as the default style), is `invalid` at that field. The
preview prints each changed field's stored values
`before` and `after`, the page's review `notes` and `preview.token`; it
records nothing, as the page's Review records nothing. The page's field
errors, no change, and a document the configuration refuses are `invalid`
with `error.fields` (`parish.<field>`, or `parish` for the form as a
whole); a version other than the applied one is `stale_version`.
`parish confirm` records the configuration request as the page's Apply
does, with `admin_cmd_parish_confirm` in the request's own transaction; a
repeat returns the original request. Both need a full-scope session, as
the page's posts record activity; neither is fresh-gated nor prompts, as
the page's action is not privileged. The command shapes are defaults,
pending Administrator confirmation.

`campaign shares-preview --expected-version … --changes … [--campaign ID]`
and `campaign shares-confirm --token … [--campaign ID]` change a
campaign's Share options through the page's own pieces: its target and
editability checks (`campaign_views._target`; a campaign the page does not
edit now is the page's own refusal, `stale_version`, as its 409), its
formset (`share_forms.ShareOptions`), its review
(`option_editing.review_options`) and its Apply (`confirm_intent` with the
page's salt, bound to the campaign, and `campaign_views._scope`), so a
token from either channel confirms on the other. The change document is
`{"options": [...], "delete": [...]}`: `options` is the kept and new
options in their new order (`id` for a saved one, none for a new one;
`name`, the label; `short_name`, the optional
[short label](../admin-portal/spec.md#campaign-configuration), blank when
left out; `free_text`, false when left out) and `delete` the
saved ids removed, as the page's Delete boxes. The document becomes the
page's own Review post, so its rules apply unchanged: every saved option
must be in exactly one of the two lists ("retained or explicitly
deleted"), so leaving one out never deletes it. The preview prints the
page's compact review lines (`label`, `before`, `after`), the `options`
the change saves and `preview.token`, and records nothing; the page's
field errors are `invalid` at `options.<n>.name` or
`options.<n>.short_name` (the document's position)
and its formset errors and unchanged safeguard at `options`; another
version is `stale_version`. An unknown campaign is `not_available` for
`campaign shares-preview`. On a locked campaign, whose page edits only the
short labels ([#1569](https://github.com/epiphany40223/parishkit/issues/1569)),
the preview admits a document that keeps every saved option, in order,
with its `name` and `free_text` and no `delete`, changing only
`short_name`; anything else is `invalid` at its place (`options.<n>.name`,
`options.<n>.free_text`, `options` or `delete`), and `campaign shares`
prints `short_names_editable` (true there, and wherever `editable` is).
`campaign shares-confirm` never looks the
campaign up (it only binds the salt), so a token confirmed against another
or an unknown campaign fails its signature as `invalid`, as the page's
Apply does. `campaign shares-confirm` records the request
with `admin_cmd_campaign_shares_confirm` in its own transaction, and a
repeat returns the original request. Both need a full-scope session;
neither is fresh-gated nor prompts, as the page's action is not privileged
and its Apply is the reviewed token. The names, the explicit `delete` list
and `--campaign` defaulting to the current campaign are defaults, pending
Administrator confirmation.

### Production transition and withdrawal

| URL names | Command or exemption |
| --- | --- |
| `go_live` | `go-live readiness` (PR 3b); `go-live preview` (Check readiness and public web address: the DNS check, printing the start token) and `go-live start --token …` (Start go-live) (PR 12); `go-live retry` also retries a failed stop (Retry stopping go-live) |
| `go_live_families` | `go-live families`, a streamed file (PR 12) |
| `go_live_prepare` | `go-live status --watch` (the step's three boxes), `go-live retry` (a failed box's Retry, which retries the same task and changes no data), `go-live refresh-again` (Refresh and check again, which starts a new attempt) and `go-live stop` (Stop go-live) (PR 12) |
| `go_live_confirm` | `go-live confirm-preview` (the Confirm Production dialog's review) and `go-live confirm --token …` (its Apply); its Stop go-live is `go-live stop` and its Refresh and check again `go-live refresh-again` (PR 12) |
| `production_progress` | `go-live progress --watch` (PR 3b); `go-live retry` (mail preparation's **Retry**), and `go-live cancel-preview --reason …` and `go-live cancel --token …` (the Cancel go-live dialog's review and Apply) (PR 12) |

The rows follow the four-step
[Go live page](../admin-portal/spec.md#go-live-page) of
[#1585](https://github.com/epiphany40223/parishkit/issues/1585), which
replaced the readiness, Testing cleanup, Family links, final confirmation and
Cancel go-live pages; the cleanup and links commands planned for those pages
retired with them. See
[Production transition](../admin-portal/spec.md#production-transition).
These steps matter again only for the next campaign. The command names
follow the page's labels (`go-live cancel` for Cancel go-live, formerly
withdraw); the URL-name rows change with the pages, since
`test_admin_page_names` checks them against the code. PR 12
([#1809](https://github.com/epiphany40223/parishkit/issues/1809)) added
every action.

`go-live readiness` and `go-live progress` read the current campaign, or the
campaign `--campaign` names, as `schedule show` does. Neither page records a
view event, so neither command does. No current campaign is
`not_available`. A refusal from the page's read is reported only after the
session is rechecked, so a session that ended during the read is exit 5.
Then an unknown campaign is `not_available`, and so is Production progress
for the current Production campaign with no confirmation receipt; any other
refusal is the page's own: readiness for a campaign that is not the current
Testing draft is `stale_version`, and Production progress for one that is
not the current Production campaign (a Testing draft included) is `denied`
(default, pending Administrator confirmation). Readiness shows the
problems as their stored codes and never the Admin report recipients.
A `go-live progress` watch stops once there is no initial mail to prepare,
once preparation is complete, or once its task has stopped: a failed task
changes nothing until **Retry** (`go-live retry`), which the document
reports as `retry_available` without its signed control.

The action commands (PR 12) act on the current campaign only, as the Go live
page does; no current campaign is `not_available`. Each runs the request-free
function the page's own view runs, with the command's caller, so every rule
the page and its owners enforce applies unchanged: the go-live gate, the
public web address check run again before anything starts or reaches
Families, the SQL cleanup, confirmation and withdrawal guards, the reason,
the pre-start-only and not-while-paused rule of Cancel go-live, and the
request keys that make each action happen once. A preview and its confirming
command mirror the page's review dialog: the preview records what it showed
in a signed (not encrypted) token; the confirming command builds it all
again, refuses when anything it showed changed (`stale_version`), and only
then mints the owner's 5-minute token itself, so no command is refused for
its preview's age (default, pending Administrator confirmation). A step
that is not in the state an action needs, a control the page does not offer
now, and a change found under the owners' locks are all `stale_version`:
read `go-live status` (or `go-live progress`) and act again. An altered token
is `invalid` before any prompt; another Administrator's token is `denied`.
Start, refresh-again, stop, confirm and cancel ask at the
[prompt](#command-line-confirmation) unless `--yes` is given, after the role
check and the token's signature check and before any transaction; the
prompt repeats the page dialog's own sentences and counts. Every
state-changing command records its `admin_cmd_go_live_<verb>` event in the
action's own transaction, so nothing is recorded when the action is not.

- **`go-live preview`** is Check readiness and public web address: it runs
  the DNS and origin check outside any transaction, then reads readiness as
  `go-live readiness` does, and prints `campaign_id`, `origin_verified`,
  `startable` (no readiness problem and the check passed), `readiness`
  (`go-live readiness`'s document) and `preview.token`, the Start go-live
  dialog's own signed preview (null unless `startable`), so a token from
  either channel starts on the other. It records activity as the page's
  post does, so it needs a full-scope session, and records no event.
- **`go-live start --token T`** is the Start go-live dialog's Apply, and the
  prompt is the acknowledgement that Testing cleanup cannot be undone. Before
  the prompt it refuses another Administrator's token (`denied`), another
  Administrator's go-live or a stop still running or failed, and a changed
  readiness (`stale_version`). The same token again, or go-live this
  Administrator already started, is no refusal and asks nothing: it starts
  nothing more (`created` false), and since nothing was asked, a new request
  it would begin is refused and rolled back. Then, as the dialog does: a
  closed campaign, any readiness problem or a changed inputs digest is
  `stale_version`; the public web address check runs again, and its failure
  is `stale_version`. Only then is cleanup started, with attempt 1, by
  `start_cleanup`, which re-reads everything under the work lock. It is
  [fresh-gated](#fresh-gated-actions-from-the-command-line) (the
  `automation_fresh_gate` event and `fresh_gated` notice) and irreversible
  (the `irreversible` notice and `automation_irreversible` incident, which
  its `record` hook adds with `admin_cmd_go_live_start`). It prints
  `created`, `request_id` and `status`, `go-live status`'s document after
  the commit.
- **`go-live status`** is the Prepare step's read, for any session, passive
  and recording nothing; `--watch` follows it until it is no longer
  `running` and Check's stop is no longer `stopping`. It prints `campaign_id`, `state` (`running`, `failed`, `again`,
  `ready`, `closed`, `stopped`, `not_started` or `confirmed`), `reason` (the
  page's cause code for `running`, `failed` and `again`), `request_id`,
  `boxes` (each `key`: `cleanup`, `refresh`, `links`, and its `state`),
  `done` and `total` (the cleanup detail line's counts), `generation_id`
  (the campaign's active link generation once checked, #205), `failed_at`, `stop_kind`, `stopped_by_other`, the
  offered actions `retry_available`, `again_available`, `stop_available`
  and `confirm_available` (never their signed controls), and `stopping`,
  Check's stop still running or failed (`state` `stopping` or
  `stop_failed`, `kind`, `done`, `total`, `retry_available`), else null.
- **`go-live retry`** retries the one failed task the current step offers a
  **Retry** for, through the page's own control minted now: on Production
  activation, mail preparation (`confirmation_progress.retry_shown`); on
  Prepare, failed cleanup (the Prepare step's `_retry`); on Check, the
  failed discard of a go-live's links stopped before #205 (Retry stopping go-live, `go_live_views._retry_stop`). It
  changes no data and does not prompt, as the page's Retry has no dialog.
  Nothing to retry is `not_available`, so an exact repeat starts no second
  retry. It prints `step` (`activation`, `prepare` or `check`), `retried`
  (`mail_preparation`, `cleanup` or `stop`) and `status` (`go-live progress`'s document for `activation`,
  else `go-live status`'s).
- **`go-live refresh-again`** is Refresh and check again, on Prepare and on
  Confirm Production after the refresh hold ended: it begins the next
  attempt, a full ParishSoft refresh that adds any missing Family link,
  after which the links are checked again; it does not delete Testing data
  again. **`go-live stop`** is Stop go-live: it stops Testing cleanup
  through its owner and keeps every Family code and link (#205); Testing
  data already deleted is not restored. Each reads the step, prompts with the page's words, then acts
  only if the step still offers the same control (the page's own unchanged
  check) and prints `status` (`go-live status`'s document after the commit;
  refresh-again also `attempt`, the attempt it began).
- **`go-live confirm-preview`** is the Confirm Production dialog's Review:
  the step must be `ready`. It prints `campaign_id`, `request_id`,
  `generation_id`, `target_state` (`active` or `scheduled`), `starts_at`,
  `start_passed`, `counts` (the counts the confirmation binds:
  `active_families` (the campaign Families, those the Families rule
  selects, #2331), `eligible_families`, `no_email_families`,
  `family_messages`, `daily_messages`, `weekly_messages`,
  `coalesced_slots`) and `preview.token`, the dialog's own binding, signed
  without a time. It records activity as the page's post does and records
  no event.
- **`go-live confirm --token T`** is its Apply. The prompt asks for the typed
  word `Production`, as the dialog does (`--yes` answers it). Then the
  dialog's checks, in its order: the same token again opens nothing new
  (`created` false); the step must still be ready on the same links; the
  public web address check runs again; the preview is built again and its
  problems, target, inputs digest and counts must match the token's (counts
  change when a send falls due since the review). Only then is the
  confirmation token minted and Production confirmed by
  `confirmation_commands.confirm`, which passes `sign_in_instant`
  irreversibly (the `irreversible` notice and `automation_irreversible`
  incident) and records `admin_cmd_go_live_confirm` through its `record`
  hook. It prints `created`, `confirmation_id`, `target_state` and
  `progress`, `go-live progress`'s document after the commit.
- **`go-live cancel-preview --reason TEXT|-`** is the Cancel go-live dialog's
  Review with its reason (more than spaces, at most 2,000 characters, else
  `invalid`). Cancel go-live is available only for a scheduled campaign
  before its start, while live delivery is not paused, and only once;
  otherwise `stale_version`. It prints `campaign_id`, `confirmation_id`,
  the `reason`, `inventory` (`occurrences`, `cancellable`, `messages`,
  `failed`, `delivered` and `blocking`, the counts the dialog shows),
  `cancellable` (nothing blocks it) and `preview.token` (null when mail
  blocks it: resolve that mail first, as the dialog says), which binds the
  dialog's own review binding and the reason, signed without a time. It
  records activity as the page's post does and records no event.
- **`go-live cancel --token T`** is its Apply. The prompt is the
  acknowledgement that deleted Testing data is not restored. Then the
  dialog's checks: the same token again cancels nothing new (`created`
  false); the cancellation is built again with the review's request key
  and must still be available, on the same confirmation, with the same
  counts and nothing blocking. Only then is its intent minted and go-live
  cancelled by `withdrawal_commands.withdraw`, which passes
  `sign_in_instant` irreversibly and records `admin_cmd_go_live_cancel`
  through its `record` hook. It prints `created`, `withdrawal_id` and
  `campaign_id`; the campaign is a Testing draft again, and Check starts
  over from readiness.
- **`go-live families`** streams the Testing responses list (each
  Testing Family's `duid` and `name`, by DUID) as CSV to standard output,
  with its document (`campaign_id`, `count`, `file_name`, `content_type`,
  `size`, `sha256`) on standard error, as other streamed files are. Only
  the current Testing draft has one (else `stale_version`). Any session may
  run it; the page records no event, so neither does the command.

### Family email sends and delivery controls

| URL names | Command or exemption |
| --- | --- |
| `mail_queue`, `mail_queue_status` | `mail queue --watch` ([#1562](https://github.com/epiphany40223/parishkit/issues/1562); replaced `send progress`, PR 3a; see below); the page's Stop this send posts, `send stop-preview` and `send stop-confirm --token …` ([#531](https://github.com/epiphany40223/parishkit/issues/531); see below); its Send to the rest posts, `send rest-preview` and `send rest-confirm --token …` ([#2546](https://github.com/epiphany40223/parishkit/issues/2546); see below) |
| `family_email_sends` | `send history` (PR 3a) |
| `delivery_control` | `send controls` ([#463](https://github.com/epiphany40223/parishkit/issues/463)), the page's read (any session; no event, as the page's read records none; see below); `send pause-preview`, `send resume-preview`, `send resolve-preview` and `send confirm --token …` (PR 7b; see below) |
| `family_portal` | `portal maintenance show` (any session; no event, as the page's read records none), `portal maintenance set --state closed\|open [--message TEXT\|-]` (PR 7a; see below) |

`mail queue` is the [Mail queue](../admin-portal/spec.md#mail-queue) page's
read, through the same request-free function (`jobs.send_reads`), and
records the page's `delivery_viewed` event on its first read only, as the
page does. Its document holds the operating `mode`, whether the current
campaign's email is `paused` (live email, or in Testing Testing email,
[#531](https://github.com/epiphany40223/parishkit/issues/531)), the
current `campaign_id` (null with none), the four
headline counts as `counts` (`queued`, `sending`, `retry_wait`, `paused`),
`other_mode_queued`, and `kinds`: one row per row of the page's By kind
table (a purpose kept only for past emails has none), in that order, with the
same four counts. `send` and `upcoming` are the Family send panel's
document, exactly as `send progress` printed them. With `--watch`, the read
is terminal once nothing is queued in the operating mode, no Family send
is in progress and none is about to start. It replaced `send progress` in
[#1562](https://github.com/epiphany40223/parishkit/issues/1562) with no
alias (see [output documents](#output-documents)).

`portal maintenance show` returns `closed`, `since`, `message` (the
Administrator's own note Families see) and `closed_by_id`, the closing
Administrator's id rather than the email address the page shows.
`portal maintenance set` needs a full-scope session and is
[fresh-gated](#fresh-gated-actions-from-the-command-line): it checks the
note with the page's `clean_message` first (`invalid`, with no prompt),
always asks at the [prompt](#command-line-confirmation) with the page's
notices, then, in one transaction, passes `sign_in_instant` (the
`automation_fresh_gate` event and notice), calls the page's `set_closed`
(`family_maintenance_started` or `family_maintenance_ended`, the
Administrator as actor) and records `admin_cmd_portal_maintenance_set`. It
returns the switch as `show` does. The switch has no version, so the
command sets the requested state as the page does; the state it already
has is the page's refusal, reported as `stale_version` with nothing
recorded, which is also what a repeat after exit 6 sees.

`send controls` is the read of
[Pause and resume mail](../admin-portal/spec.md#live-delivery-pause),
through the page's own request-free status
(`delivery_control_commands.controls`), for the current campaign only (none
is `not_available`). It is Administrators only (`CONFIGURE`), admitted
passively so any session scope reads, with no event, as the page's GET
records none. It prints counts, times and choices, never a recipient, a
message or a provider response, and the pausing Administrator's own reason,
as the page shows it. Mail types are values (`kind`) in lists, never member
names. The facts print whatever the campaign: `paused`, `paused_at`,
`reason`, the live mail `inventory` by state and type, `next_due` and the
provider and sender check (`health`). What the page draws only under its
`available` check (a current Production campaign that is scheduled, active
or closed, or in Testing the current draft campaign before go-live starts,
[#531](https://github.com/epiphany40223/parishkit/issues/531)) follows the
page's nesting: `pause_available`,
`resume_available` and `resolve_available` are false without it; the
Resolve held messages choices (`resolution`) are null unless
`resolve_available`; and `family_recovery` and `report_recovery` (the
overdue report emails) are null unless the campaign is also paused, and
always in Testing, which has no recovery plan. In Testing no sender check
applies: `health` is `ready` exactly while paused and never `required`. The
fingerprints a preview binds are internal, so they do not print. The
[operator guide](../../../guides/stewardship-admin-automation.md#pause-and-resume-mail)
lists the fields.

The Mail queue's [Stop this send](../admin-portal/spec.md#stop-this-send)
control is `send stop-preview` and `send stop-confirm --token TOKEN|-`
([#531](https://github.com/epiphany40223/parishkit/issues/531)), for the
send the Family send progress panel shows, in Testing or Production. They
run the page's own functions in `family_send_stop_commands` (`preview` and
`confirm`) with the command's caller, so every check the page makes, and
`stewardship_family_send_stop_guard_v1` beneath `confirm`, apply unchanged.
They need the role that may pause live delivery. `send stop-preview` needs a
full-scope session, as the page's preview post records activity, records
no event, and prints `campaign_id`, `definition_id`, `revision_id`, `kind`,
`mode`, `due_at`, `expires_at`, the preview's counts (`impact`) and
`preview.token`, the page's own five-minute signed binding, so a token from
either channel confirms on the other. With no send to stop it is
`stale_version`. `send stop-confirm` is
[fresh-gated](#fresh-gated-actions-from-the-command-line) and always asks
at the [prompt](#command-line-confirmation) (`--yes` answers it), naming
the send, its counts (the Families not reached yet as "not known yet", and
`null` in the preview's `impact`, while the Family list is being refreshed)
and the page's own caution (for an invitation, that reminders whose time
passes before it reaches those Families are skipped for them), after the
role check and
the token's signature check (an altered token is `invalid` before the
prompt). The page's `confirm` records the stop and the page's own
`family_send_stopped` event, and its `record` hook records the command's
`admin_cmd_send_stop_confirm` beside it in that transaction. It prints the
applied counts. An expired or out of date token, or a send already
stopped, is `stale_version`, and another Administrator's is `denied`.

The Mail queue's [Send to the rest](../admin-portal/spec.md#send-to-the-rest)
control is `send rest-preview` and `send rest-confirm --token TOKEN|-`
([#2546](https://github.com/epiphany40223/parishkit/issues/2546)), for the
stopped send the Mail queue's offer line names (the choice
[Which send](../background-processing/spec.md#sending-a-stopped-send-to-the-rest)
describes; `revision_id` names it). They run the page's own
functions in `family_send_rest_commands` (`preview` and `confirm`) with the
command's caller, so every check the page makes applies unchanged, and the
schedule change they record is the one `schedule preview` and `schedule
confirm` would record (see
[Sending a stopped send to the rest](../background-processing/spec.md#sending-a-stopped-send-to-the-rest)).
They need the role that may stop a send. `send rest-preview` needs a
full-scope session, as the page's preview post records activity, records no
event, and prints `campaign_id`, `definition_id`, `revision_id`, `kind`,
`mode`, `due_at`, `stopped_at`, `send_at` (the new send time), `sent` (the
Families who got the stopped send), `families` (the Families who get it,
`null` while the Family list is being refreshed), `failed` (how many of
them had their email of the stopped send fail), `blocking` (the stopped
send's work that blocks the change), `reason` (why there is nothing to
confirm, or `null`: `changing` for another change to the schedule still
waiting, `notdue` for a send time still to come, `sending`, `unknown`,
`nobody` (also once the campaign's end has passed) or `rule` (an
invitation in the campaign's first minute, or any other refusal of the
schedule review), as the page's offer line words them), `problems` (the
schedule rules' refusals, in the page's words), `expires_at` and `preview`
(`{"token"}`, or `null` when there is nothing to confirm). With no stopped
send to send (none, its schedule already changed, its own Send to the rest
still being applied, or a campaign that no longer sends it) it is
`stale_version`. `send rest-confirm` is
[fresh-gated](#fresh-gated-actions-from-the-command-line) and always asks
at the [prompt](#command-line-confirmation) (`--yes` answers it), naming the
send, its new send time, the Families who get it (or "not known yet") and
which reminders are skipped, after the role check and the token's signature check (an altered token is
`invalid` before the prompt). The page's `confirm` records the
configuration request and the page's own `family_send_rest_requested`
event, and its `attach` hook records the command's
`admin_cmd_send_rest_confirm` beside them in that transaction. It prints
`created`, `definition_id`, `revision_id`, `send_at`, `families` (the
count the confirmation recounted under the work lock, as its event
records) and `request`, the configuration request's status as `config
request show` reads it. An expired or out of date token, a send already
sent to the rest, another change to the schedule still waiting, or no
Family left is `stale_version`, and another Administrator's is `denied`.
Repeating a confirmed token passes the fresh gate again, returns the same
request with `created` false and records nothing.

The page's controls are `send pause-preview --reason TEXT|-`,
`send resume-preview --reason TEXT|-`,
`send resolve-preview --decision release|cancel|clear [--type KIND …]
--reason TEXT|-` and `send confirm --token TOKEN|-`
([#463](https://github.com/epiphany40223/parishkit/issues/463)), for the
current campaign only. They run the page's own functions in
`delivery_control_commands` with the command's caller (`preview_pause`,
`preview_resume`, `preview_resolution` and `confirm`), so every check the
page makes, and `stewardship_delivery_control_guard_v1` beneath `confirm`,
apply unchanged; in particular a Production resume is refused while any
mail is still being handed to the mail service or not sure it arrived (a
Testing resume is not, as on the page). They add no send
path: a resume or a release lets held mail go through the ordinary delivery
workers, as the page's does. The previews need a full-scope session, as
the page's preview posts record activity, and record no event; `--type` is
the Resolve held messages form's message types (`receipt` and
`admin_report`, the report emails, which replaced the digests in #1786;
`daily_digest` and `weekly_digest` stay for digests held from before), which Release and Cancel need and Clear refuses (a usage
error, as the form cannot send either). Each prints `action`, `campaign_id`, the
`reason`, `expires_at`, the bound `inventory` as `send controls` prints it,
a resume's `plan` (`before_start` or `family`, with `family_recovery` and
`report_recovery`; `testing` in Testing, which releases every held Testing
email), a resolution's `resolution` (`decision`, `types` and
each type's follow-up `coverage`) and `preview.token`, the page's own
five-minute signed binding, so a token from either channel confirms on the
other; the binding's fingerprints are no document member and travel only
inside that signed (not encrypted) token, as in the page's form. A control the page does not
offer now, a needed sender check, or uncertain mail is `stale_version`; a
reason the page refuses is `invalid`. `send confirm` is
[fresh-gated](#fresh-gated-actions-from-the-command-line) and always asks at
the [prompt](#command-line-confirmation) (`--yes` answers it), naming the
action, the reason, the counts and the page's own caution for that
preview (for a resolution, with each type's follow-up coverage), after the role check and the token's signature check (an
altered token is `invalid` before the prompt). The page's `confirm` then
passes `sign_in_instant` in its own transaction (`automation_fresh_gate` and
the `fresh_gated` notice) and records the control, whose effect records
the page's own events (`campaign_pause` or `campaign_resume`; for a
resolution `delivery_held_<decision>`, with `campaign_resume` when it ends
the pause), and its `record` hook records
the command's `admin_cmd_send_confirm` beside them in that transaction. An expired or out of
date token is `stale_version`, another Administrator's `denied`, and a
guard refusal `denied` with nothing recorded. An exact repeat returns the
original control (`created` false) and records nothing. It returns
`created`, `command_id`, `action` and `status`, `send controls`'s document
read after the commit.

There is no separate "cancel" action today. Stopping a send is the delivery
pause, and closing work is the closed-campaign resolution. See
[live delivery pause](../admin-portal/spec.md#live-delivery-pause) and
[Mail queue](../admin-portal/spec.md#mail-queue).

### Testing sends

| URL names | Command or exemption |
| --- | --- |
| `campaign_mail` | `test sample-preview`, `test sample` (PR 6b) |
| `campaign_mail_families` | `test families-preview REVISION_ID --family DUID …` (with `--names [--timezone ZONE]`, the names as an export, [#817](https://github.com/epiphany40223/parishkit/issues/817)), `test families --token …`, `test status` (PR 6c) |
| `schedule_email_test` | Permanent: New and Edit scheduled email's test of text typed on the page and not saved ([#446](https://github.com/epiphany40223/parishkit/issues/446)); `test sample` tests a saved email, through the same `campaign_mail` send path |

`test sample-preview REVISION_ID [--request-key UUID]` (PR 6b) is the
Preview and test email page's review, through the page's own `prepare` and
`recent_tests`, for the current campaign only: there is no `--campaign`,
as the Admin portal has one campaign for now (the single-campaign interim,
[#145](https://github.com/epiphany40223/parishkit/issues/145)). It returns the sample's subject,
whether a Testing recipient is set (never its address, and never the
message body), the page's `pending` and `unknown` flags, its recent tests
and `preview.token`, the page's own signed binding, whose key is the
request key, so a token crosses between the page and the command line. A
token is signed, not encrypted, so the binding holds the Testing
recipient's SHA-256 digest (`campaign_mail.recipient_digest`), never the
address; a changed recipient still invalidates the preview. It
admits read-only and records no event, as the page's view does neither.
`test sample --token TOKEN|-` is the page's send, through `request_sample`
in the delivery pages' command scope, recording `admin_cmd_test_sample` only
for a new key; a repeat returns the original test. The page shows its
acknowledgement ("A previous test may have arrived; I want to send another
test.") only while an earlier test's outcome is unknown, so the command
reads that before any transaction and asks at the
[prompt](#command-line-confirmation) only then; `--yes` answers it. An
outcome that becomes unknown after that read is still refused (`invalid`).
An expired or out-of-date preview (including one whose revision has since
left the active configuration), or a test already pending, is
`stale_version`; an altered token `invalid`; another Administrator's token
`denied`. Each refusal rolls the send back, so none is `outcome_unknown`.

`test families-preview REVISION_ID --family DUID …` (PR 6c) is the Send to
chosen Families page's review, through the page's own `prepare` and
`parse_family_duids` (at most ten distinct DUIDs), for the current Testing
draft. It returns each DUID given with `eligible` and `eligibility` (the
page's reason code), `available`, `in_progress`, `held`,
`credentials_ready`, `testing_recipient_set` and `preview.token`, the page's
signed binding keyed by the request key, which holds the recipient's
digest, not its address (as for `test sample`); never a Family name. It admits
read-only and records no event. An email no current schedule uses, or a
campaign that is not the current Testing draft, is `denied`. `test families
--token TOKEN|-` always asks for the page's acknowledgement ("I understand
that these real Families' names and codes will be sent to the Testing
recipient.") at the [prompt](#command-line-confirmation) before any
transaction, then runs the page's `request_tests` in the delivery pages'
command scope, where the session runs it as a
[fresh-gated action](#fresh-gated-actions-from-the-command-line) and
leaves the `automation_fresh_gate` event and notice. It records
`admin_cmd_test_families` only for a new key, and a repeat, from either
channel, returns the original tickets (`id`, `sequence`, `state`,
`task_id`; no DUID or Family id). A stale preview (including one whose
revision has since left the active configuration), credentials not ready,
held work, an ineligible Family or too many tests in progress are
`stale_version`; an email no current schedule uses any more is `denied`, as
for the preview. Each refusal rolls the send back, so none is
`outcome_unknown`. `test status` is the page's recent tickets for any session,
without DUIDs (a default, pending Administrator confirmation), and records
no event. The worker, not this process, renders each message, which goes
only to the Testing recipient.

The page shows each Family's name beside its DUID so the Administrator
recognizes the Families; the command line prints none.
`test families-preview … --names [--timezone ZONE] [--format FORMAT]
[--request-key UUID]`
([#817](https://github.com/epiphany40223/parishkit/issues/817)) runs the
same review and, in its transaction, captures the names the page's
`prepare` read (`snapshot_family_names`) into a `family_test_names` export
keyed by the preview's request key, through the shared
[export lifecycle](#reports-and-exports): the worker renders the file and
`export fetch` downloads it, so the names reach only the file. The document
is the preview's with `export`, the export's `export status` document (it is
null without `--names`). The file is XLSX (the
[default](../ui-conventions/spec.md#downloaded-files)), CSV or PDF
(`--format`, [#966](https://github.com/epiphany40223/parishkit/issues/966)),
each with Family then Family DUID, in the page's order (the page's Reviewed
Families table also shows each Family's status)
([#932](https://github.com/epiphany40223/parishkit/issues/932)). The rows
hold no times, so `--timezone` is optional: it sets the file's capture and
request times, which otherwise use the parish's time zone
([Time zones rule](../ui-conventions/spec.md#downloaded-files),
[#1679](https://github.com/epiphany40223/parishkit/issues/1679)). `--timezone`
and `--format` need `--names` (`usage` otherwise); without `--request-key` the new key is written to standard error
first. Unlike the plain review, it changes state: it admits as a form post
(recording activity) and runs in the export commands' scope, and records the
export service's `export_requested` and, only for a new export,
`admin_cmd_export_family_test_names`; the catalog names that event. The same
key with the same revision, DUIDs, format and time zone returns the same
export; the
same key for another selection is `invalid`. The capture
(`stewardship_family_test_names_export_snapshot`, migration 0037) is
guarded in SQL: only an Administrator, for the current Testing draft, with
one `{"duid", "name"}` row per reviewed DUID in the review's order; the
export needs the configure capability to read, as the page does. Migration
0037 admitted only CSV for this kind; `0049_family_test_names_formats.sql`
widens that arm of `export_report_known` to CSV, XLSX and PDF. The file is
[point-in-time](../operations/spec.md#point-in-time-exports): its capture is
deleted when the export ends, so nothing regenerates it.

### Reports and exports

| URL names | Command or exemption |
| --- | --- |
| `reports` | `report list` (PR 8c) |
| `campaign_comparison` | `report comparison [--day N]` ([#1018](https://github.com/epiphany40223/parishkit/issues/1018) slice 3, [campaign history](../campaign-history/spec.md#command-line)): aggregates only, with the small-count protection |
| `campaign_comparison_export` | `export comparison [--day N] --format F [--timezone Z]` ([#1018](https://github.com/epiphany40223/parishkit/issues/1018) slice 6, [downloads](../campaign-history/spec.md#downloads-and-sharing)): the page's download form, through the same capture (`comparison_exports.read_capture`) and service (`create_comparison_export`), with the page's `campaign_comparison_exported` and `admin_cmd_export_comparison`; without `--timezone` the file's request time uses the parish's time zone ([#1161](https://github.com/epiphany40223/parishkit/issues/1161)) |
| `daily_digest_chart`, `daily_digest_download` | Permanent: PNG images; the data is in the matching report or `report-email copy` read |
| `financial_report`, `limitations_report`, `information_queue` | `report financial`, `report limitations`, `report information`: summaries and counts (PR 8c; `report limitations` was `report talents` until #970), by worklist stage with `--stage` ([#1735](https://github.com/epiphany40223/parishkit/issues/1735)); Family-level rows only as exports (PR 8e, PR 8h for limitations). The worklists' decisions ([#1685](https://github.com/epiphany40223/parishkit/issues/1685)) are `limitations decide` and `information decide`, through the pages' own `LimitationDecisions` and `InformationDecisions` services; `information list` prints the requests' ids, versions, stages and actions, never their content ([#1735](https://github.com/epiphany40223/parishkit/issues/1735)) |
| `pledges_to_enter`, `pledges_to_enter_export` ([#1686](https://github.com/epiphany40223/parishkit/issues/1686)) | `report pledges` (counts by stage), `pledges decide` and `export pledges` ([#1733](https://github.com/epiphany40223/parishkit/issues/1733)), through the page's own read, `PledgeDecisions` service and `export_body`; the rows with their ids and versions only as `export pledges --format jsonl`, as for `export census` |
| `review_wizard`, `review_wizard_page` ([#2123](https://github.com/epiphany40223/parishkit/issues/2123)) | Permanent: the [review wizard](../review-pipeline/spec.md#review-wizard) is a browser view of the five review tables one Family or Member at a time; each stream's `report` and `decide` commands already read and decide every item it shows |
| `information_item`, `information_contacts_status` (its Contact details' passive status, [#1863](https://github.com/epiphany40223/parishkit/issues/1863)) | One Family's submission and its follow-up history: `followup information-show ITEM_ID` ([#463](https://github.com/epiphany40223/parishkit/issues/463) PR 11b; see [users and follow-up](#users-and-follow-up)); it prints only the item's state and history, and the submission's content comes through `export information` (PR 8e) |
| `ministry_report` | `report ministry`, and `report ministry --ministry DUID --requests join\|leave` for one Ministry's join or leave count (PR 8c); rows only as exports (PR 8e). The Members joining and leaving pages (`ministry_joiners`, `ministry_leavers`) were retired ([#1157](https://github.com/epiphany40223/parishkit/issues/1157)); the commands stay, and `export ministry`, which writes one Ministry's join or leave list, now covers this summary, whose counts it lists. Since [#1133](https://github.com/epiphany40223/parishkit/issues/1133) the page is one Ministry requests page with the follow-up queue: its By Ministry counts are `report ministry`'s summary, and its queue is `followup list` (PR 11a). For Staff and Administrators each summary row also carries the Leaders column's status as `leaders` ([#1594](https://github.com/epiphany40223/parishkit/issues/1594)), read through the page's audited definer under the command's own session; a Ministry leader's rows have none |
| `past_campaign_archive` | `export archive` ([#1018](https://github.com/epiphany40223/parishkit/issues/1018) part (a), [archive export](../campaign-history/spec.md#download-campaign-archive)): Past campaigns' Download campaign archive, through the same service (`create_archive_export`), with the page's `campaign_archive_exported` and `admin_cmd_export_archive`; [fresh-gated](#fresh-gated-actions-from-the-command-line) |
| `financial_export`, `information_export` | `export financial`, `export information` (PR 8e; `--stage` as the worklist's export pane, [#1735](https://github.com/epiphany40223/parishkit/issues/1735)); `export financial` is [fresh-gated](#fresh-gated-actions-from-the-command-line). `export ministry` still captures one Ministry's join or leave list, whose page form (`ministry_export`) was retired with the lists (#1157) |
| `family_directory`, `family_directory_export` | Export only: `export directory`, the Family-code directory, for the current campaign only until #145 (PR 8f); [fresh-gated](#fresh-gated-actions-from-the-command-line) |
| `family_directory`, `family_directory_export` with mailing columns | Export only: `export postal`, the mail merge (PR 8f); [fresh-gated](#fresh-gated-actions-from-the-command-line) |
| `find_family` | Permanent: a search by name; the command line takes no text that names a Family, and `export directory` is the file. This follows the pending "no search" default (PR 8e); if the Administrator allows searches, it becomes `--filter search=` on `export directory` |
| `timeline`, `timeline_export` | One Family's Timeline (#1570), so export only: the page's export form and `export family-timeline FAMILY_RECORD_ID` (PR 8g, migration 0063); [fresh-gated](#fresh-gated-actions-from-the-command-line) |
| `family_open_form` (new, #529) | Permanent: Open form signs this browser in to the Family form for a Family on the phone, a browser hand-off by nature; Families' responses are read through `report responses` and the directory exports with its Response filters |
| `limitations_export` | `export limitations [--stage S] [--show S] [--format F] [--timezone Z]` (PR 8h, [#463](https://github.com/epiphany40223/parishkit/issues/463)): the page's download through the page's own writer (`limitation_views.export_body`), with #752's audit fields; `--format jsonl` adds each answer's item id, version and actions for `limitations decide` ([#1735](https://github.com/epiphany40223/parishkit/issues/1735)) |
| `census_changes`, `census_changes_export` | `report census`, counts ([#463](https://github.com/epiphany40223/parishkit/issues/463)); the rows through `export census` (PR 8h, [#463](https://github.com/epiphany40223/parishkit/issues/463)). A row's Entered in ParishSoft, Ignore and Reopen ([#528](https://github.com/epiphany40223/parishkit/issues/528)) post to `census_changes`; their command is `census resolve PROPOSAL_ID --action entered\|ignored\|reopened` ([#463](https://github.com/epiphany40223/parishkit/issues/463)), through the same `census_resolution` service. An Automatic row's Review (Accept, Ignore, Back to To review; ADM-09) posts there too; its command is `census review PROPOSAL_ID --decision accepted\|ignored\|unreviewed` ([#528](https://github.com/epiphany40223/parishkit/issues/528); `accepted` since [#1755](https://github.com/epiphany40223/parishkit/issues/1755)), through the same `census_review` service. The Review's Edit value and Clear edit (ADM-09.04) are `census edit PROPOSAL_ID --value TEXT\|- \| --clear`, and its Use the Family's value anyway (ADM-09.03) is `census resolve-conflict PROPOSAL_ID` ([#1434](https://github.com/epiphany40223/parishkit/issues/1434)), through the same service |
| `update_parishsoft`, `update_parishsoft_confirmation`, `update_parishsoft_retries` ([#528](https://github.com/epiphany40223/parishkit/issues/528), [#1688](https://github.com/epiphany40223/parishkit/issues/1688)) | `census update-check`, `census update-plan`, `census update-confirm` and `census update-rerun` ([#1755](https://github.com/epiphany40223/parishkit/issues/1755)): the [Update ParishSoft](../reports/spec.md#update-parishsoft) page's Check ParishSoft, plan, Apply and Run again, through the page's own checks and the same `publication_tasks` services; see [the commands](#update-parishsoft-commands) |
| `report_export_create`, `report_export`, `report_export_cancel`, `report_export_retry`, `report_export_download` | `export create` (and `export exact create`, the latest-data export, whose page form [#1537](https://github.com/epiphany40223/parishkit/issues/1537) removed), `export status --watch`, `export cancel`, `export retry`, `export download --stream` (PR 8b; `report_export_regenerate` and `export regenerate` were removed by [#1398](https://github.com/epiphany40223/parishkit/issues/1398)); an exact request's status, cancel and retry, which these pages also serve, are `export exact status --watch`, `export exact cancel` and `export exact retry` (PR 8h) |
| `report_emails`, `report_email_new`, `report_email_edit`, `report_email_schedule_preview`, `report_email_changes`, `report_email_send_now` | `report-email list`, `report-email show`, `report-email sends`, `report-email preview`, `report-email confirm`, `report-email render`, `report-email send-test`, `report-email send-now` ([#1786](https://github.com/epiphany40223/parishkit/issues/1786), [report emails](../report-emails/spec.md#command-line)); the row actions post Pause, Resume and Delete to `report_email_changes` and Send now to `report_email_send_now`; New and Edit review and apply on their own page (`create`, `edit` and, from Edit, `skip` entries), and the editor's live schedule preview (`report_email_schedule_preview`) is `report-email show`'s next sends for a saved report |
| `report_email_send`, `daily_digest_snapshot`, `weekly_digest_snapshot`, `weekly_digest_item` | `report-email sends`, `report-email copy SEND`: each block's figures, each request's identifier and states, and for a report email's send its as-of line, how it was sent and recipients by kind (outside addresses to Administrators only), as the page shows them ([#1946](https://github.com/epiphany40223/parishkit/issues/1946)); a request's text stays on the page (#1786; replaced `digest daily` and `digest weekly`, PR 8d) |
| `weekly_digest_manual` (retired) | Retired with `digest weekly-request` by Report emails delivery PR 5 (#1786); Send now of a report is `report-email send-now` |
| `emailed_reports` (retired) | Retired with `digest list` by Report emails delivery PR 5 (#1786); the past sends are `report-email list` and `report-email sends` |
| `report_email_send_item`, `report_email_send_image` ([#1786](https://github.com/epiphany40223/parishkit/issues/1786), [#1946](https://github.com/epiphany40223/parishkit/issues/1946)) | A listed request's own page in a saved copy (`report-email copy SEND` prints each request's identifier and states; its text stays on the page), and the chart images of the email as it was sent, the snapshot's own (permanent: PNG images) |
| `report_email_render`, `report_email_preview_image` ([#2035](https://github.com/epiphany40223/parishkit/issues/2035)) | `report-email render REPORT`: a saved report's Preview, its subject, text part and recipients ([report emails](../report-emails/spec.md#preview)); the editor's Preview of the unsaved form posts to `report_email_new` or `report_email_edit`. The preview's chart images are drawn again for the dialog (permanent: PNG images) |
| `report_email_test` ([#2036](https://github.com/epiphany40223/parishkit/issues/2036)) | `report-email send-test REPORT`: a saved report's Send a test to me, sent only to the Administrator ([report emails](../report-emails/spec.md#send-a-test-to-me)); the editor's button for the unsaved form posts to `report_email_new` or `report_email_edit` |
| `logs`, `logs_export` | `logs list`, `logs export` (PR 8a) |
| `past_campaigns`, `past_campaign_review`, `past_campaign_import`, `past_campaign_removal` | `history list`, `history preview -`, `history confirm`, `history remove` ([#1018](https://github.com/epiphany40223/parishkit/issues/1018), [campaign history](../campaign-history/spec.md#command-line)): the Past campaigns page's list, Review (the workbook on standard input), Apply and Remove. The commands came first (slice 2), listed in `admin_parity.AHEAD_OF_PAGE` until the page (slice 4); that list is empty now |

`logs list` and `logs export` read through `audit.log_reads`, the functions
the System logs page and its download use, with every one of the page's
filters (including #536's text, Ministry and subject, and #953's
Activity, `--activity`), so a filter the page
refuses is `invalid`, and under the page's statement limit
(`log_reads.bounded_read`), whose stop is recorded as a timeout and is
`unavailable`. `logs list` admits passively (any
session) and records the page's `system_logs_viewed` with its count. Its
entries carry identifiers and stored values, never the actor email address
the page shows or a Family's or member's DUID from an entry's detail (see
[personal data on the command line](#personal-data-on-the-command-line)).
`logs export` needs a full-scope session, admits as the download's form
post does, and records the page's `system_logs_exported` with its count;
it streams the page's file (CSV, XLSX or JSON Lines; CSV and JSON Lines
byte for byte). As on the page, the export event is
recorded once the file is built, before its bytes are written, so a
download that breaks off is still recorded. The page keeps no record of a
download, so the command keeps none either, and `export fetch` does not
apply. The document shapes, the leaving out of the actor email and DUIDs,
and the stream without an export record are defaults, pending
Administrator confirmation; the
[operator guide](../../../guides/stewardship-admin-automation.md#system-logs)
lists the fields.

The `report` commands (PR 8c) read the current campaign's report pages
through the functions the pages use (`guarded_participation` and the
campaign statistics, `response_metrics`, `financial_page`,
`limitations_report`, `information_page`, `ministry_page`, and the Admin
menu's entries for `report list`), inside the same campaign read guard,
and print counts, summaries, stored keys and identifiers only (see
[personal data on the command line](#personal-data-on-the-command-line)).
Each admits passively with its page's own admission, so a session of any
scope (read-only included) may run it, and records its page's own view
events through the page's audit function; where the page's event counts
the rows it displayed, the command's counts 0. A read the page answers
with 503 (its database, guard or inputs failing, or a value it could not
shape) is `unavailable` (exit 3, retry). `report participation` prints the `fact_set_id` that
`export create --fact-set` takes. `report list` lists the Response
dashboard twice, once per command (`report responses` and `report
participation`), since the page shows both reads
([#1537](https://github.com/epiphany40223/parishkit/issues/1537)). Reading the current campaign only (no
`--campaign` until #145), the summaries without search or filtered rows,
and the stored keys for share options are defaults, pending
Administrator confirmation; the
[operator guide](../../../guides/stewardship-admin-automation.md#reports)
lists the fields and options.

`report census` ([#463](https://github.com/epiphany40223/parishkit/issues/463))
is Census changes through the page's own pieces: its admission
(`census_change_views._principal`, the census capability, so Administrators
and Staff, never a Ministry leader), passive so any session scope reads,
then the shared report read (current campaign, `admit_report_read`, the
campaign read guard and the session recheck), the page's `CensusQuery`
with every filter but the search (`--status`, `--history`, `--route`,
`--kind`, and `--start`, `--end` and `--zone` as `report information`
takes them; the page no longer offers the dates, which these commands keep,
[#1888](https://github.com/epiphany40223/parishkit/issues/1888)) and the
page's `census_changes`. The filters are parsed once
the reader is admitted, so a refused one is `invalid` after the session
recheck. Its rows name Families and Members with their contact details, so
it prints counts only: the rows the filters keep, by route and by kind,
and every change of the campaign by status key (the counts the Status
filter's choices show). It records the page's
`census_changes_viewed` with a `count` of 0, and `report list` offers it,
as the menu does. The
[operator guide](../../../guides/stewardship-admin-automation.md#reports)
lists the fields.

`census resolve PROPOSAL_ID --action entered|ignored|reopened
--expected-version VERSION [--note TEXT|-] [--request-key KEY]`
([#463](https://github.com/epiphany40223/parishkit/issues/463)) is a Census
changes row's Mark entered in ParishSoft, Ignore and Reopen
([#528](https://github.com/epiphany40223/parishkit/issues/528)): full scope,
keyed, and not fresh-gated, as the page's action is not privileged.
`entered` takes only an accepted change (#1890: Entered by hand follows an
Accept, so a To review one is invalid; accept it with `census review`
first), and `export census` lists it among a row's actions only then. Reopen
also undoes a terminal outcome (Entered by hand, Entered incorrectly,
Confirmed, Updated in ParishSoft, and Already in ParishSoft from before
[#1890](https://github.com/epiphany40223/parishkit/issues/1890)) as the
page's Back to review does
([undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage),
[#1840](https://github.com/epiphany40223/parishkit/issues/1840)), so no action asks first any more, and it takes no `--yes`
([#1893](https://github.com/epiphany40223/parishkit/issues/1893): the
Administrator removed it, with no backwards compatibility, so a script that
still passes it is a usage error, exit 2). It admits as the page's post does (`census_change_views._principal`,
recording activity), then in the page's command scope
(`task_retries.command_scope`, that admission repeated around the effect)
checks the current campaign as the page does (`admit_report_read`), finds
the Live change in it (any other is `not_available`) and calls the page's
`census_resolution.resolve_census_change`, which checks the action's
capability (reopening an Ignore is the Administrator's, with an optional
note since [#1889](https://github.com/epiphany40223/parishkit/issues/1889);
undoing a terminal outcome, with its required note, is Staff's too), the
version and the row's
state, and records `census_change_updated`. In the same transaction the
command records `admin_cmd_census_resolve`, only for a new key: the key is
the page's `request_key`, so a repeat with the same intent returns the
first resolution (`created` false) and another intent is `invalid`; the
campaign is checked first, so a repeat after the current campaign changed
is `not_available`. A
changed version, or the page's racing second write (a unique violation),
is `stale_version`; an action the row's state does not allow, or a Reopen
that undoes a terminal outcome without a note, is `invalid`, as the page's
400. It prints the resolution's
ids, versions and times and the change's state (`version`, `decision`,
`execution`), never the note, Family, Member or value. A change's id and
version come from `export census --format jsonl` (`proposal_id`,
`version`), as described below.

`census review PROPOSAL_ID --decision accepted|ignored|unreviewed
--expected-version VERSION [--note TEXT|-] [--request-key KEY]`
([#528](https://github.com/epiphany40223/parishkit/issues/528)) is an
Automatic row's Review on the same page (Accept, Ignore, Back to To review;
[Automatic census review](../reports/spec.md#automatic-census-review)): full
scope, keyed, not fresh-gated, and never prompting, because every review can
be changed again until publication of the change starts and the page asks
nothing. It checks the Administrator's `PUBLISH_CENSUS` first
([#1341](https://github.com/epiphany40223/parishkit/issues/1341)), so Staff
are `denied` before the note is read, then runs exactly as `census resolve`
does (the same admission, command scope, campaign check, Live-change lookup
and key handling) but calls the page's
`census_review.review_census_change`. Every rule is therefore the page's, in
Python and in its SQL guard: a census change the worklist lists (since
[#1683](https://github.com/epiphany40223/parishkit/issues/1683), By hand
ones too), open only (`pending`, `conflict` or `failed`; never `queued` for
publication nor final), a decision different from the current one, a note
to send an ignored change back to review, and no Accept of a Conflict
(`census resolve-conflict` decides one); any of them is `invalid`. The service records `census_change_updated`, and the
command `admin_cmd_census_review` in the same transaction, only for a new
key. A changed version or the racing second review is `stale_version`. It
prints the review's ids, decision, version and time and the change's state,
never the note, Family, Member or value. No preview token is used: the
page's own protection is the version and the request key, which the command
takes too.

The census commands speak the
[review pipeline](../review-pipeline/spec.md#decisions)'s words (decision 7,
[#1755](https://github.com/epiphany40223/parishkit/issues/1755)): the
review decision is `accepted`, never `approved`, with no alias. Only what
the command line takes and prints changes; the stored decision stays
`approved` ("words change, stored values do not"). So `census review
--decision accepted` records an `approved` review, and every `decision` the
census commands print (a review's, and the change's state in `proposal`)
and `export census --format jsonl`'s `reviews` say `accepted` where the
database holds `approved`.

`census edit PROPOSAL_ID --expected-version VERSION (--value TEXT|- |
--clear) [--note TEXT|-] [--request-key KEY]`
([#1434](https://github.com/epiphany40223/parishkit/issues/1434)) is the same Review's Edit value (`--value`) and Clear edit
(`--clear`) ([ADM-09.04](../reports/spec.md#automatic-census-review)), and
`census resolve-conflict PROPOSAL_ID --expected-version VERSION [--note
TEXT|-] [--request-key KEY]` its Use the Family's value anyway (ADM-09.03).
Both take `census review`'s shape: full scope, keyed, not fresh-gated and
never prompting (an edit can be changed or cleared, and `census review
--decision ignored|unreviewed` puts a resolved change back to Conflict),
the Administrator's `PUBLISH_CENSUS` checked first, then the same
admission, command scope, campaign check, Live-change lookup and key
handling. They call `census_review.edit_census_change` and
`census_review.resolve_census_conflict`, so every rule is the page's, in
Python and in 0107's and 0108's SQL: an Automatic Member change, open
(never `queued` nor final); an edited value read as the Family form reads
its own answer and fitting ParishSoft's request schema; a resolution only
on a `conflict` whose ParishSoft value is known, one change at a time and
never in bulk. A value the change cannot take is `invalid`, with the
service's static reason in `error.fields` (field `value`), never the value;
the command refuses more than 1,000 characters itself, the same way.
An edit that would change nothing (the same value, a clear with no edit, or
the Family's own answer with no edit) records nothing and returns
`unchanged` true with no `review`, as the page's notice says so. Any other
refusal is `invalid`, and a changed version or racing write
`stale_version`. The services record `census_change_updated`, and the
commands `admin_cmd_census_edit` and `admin_cmd_census_resolve_conflict` in
the same transaction, only for a new key. `census edit` prints the review's
ids, version and time and whether an edit is now set (`edited`);
`census resolve-conflict` prints `census review`'s document. Neither prints
the value, the note, the Family or the Member. Standard input carries only
one of `--value -` and `--note -`.

`report pledges [--stage to_review|conflict|to_enter_by_hand|entered_by_hand|entered_incorrectly|confirmed|ignored|all]`
([#1733](https://github.com/epiphany40223/parishkit/issues/1733)) counts
[Pledges](../reports/spec.md#pledges) as `report census`
counts Census changes: the page's admission (`pledge_review_views._principal`:
Administrators and Staff, never a Ministry leader), passive so any session
scope reads, the shared report read, and the page's `pledge_rows` without a
search. A campaign without Financial stewardship is `not_available`. Each row
names a Family and its pledge, so it prints counts only: `matching` (the
rows at `--stage`, To review by default, as on the page), `total`, and
`stages`, every pledge by stage including zeros. It records the page's
`pledges_to_enter_viewed` with a `count` of 0, and `report list` offers it,
as the menu does. `export pledges` takes the same `--stage` with `--format
csv|xlsx|pdf|jsonl` and `--timezone`, streamed as `export census` is: CSV,
XLSX and PDF are the page's own file (`pledge_review_views.export_body`);
`jsonl` is the command's own format, the files' columns under fixed keys plus
`item_id`, `version` and `actions` (the decisions the reader may record on
the row now, empty while other campaign work holds the campaign), the same
recorded exception as `export census`'s. It records the page's
`pledges_to_enter_exported` with the rows in the file, and no `admin_cmd_*`
event.

`pledges decide --action accept|edit|ignore|back_to_review|entered_by_hand
--item ID:VERSION [--item ...] [--amount TEXT --frequency F] [--note TEXT|-]
[--request-key KEY]`
([#1733](https://github.com/epiphany40223/parishkit/issues/1733)) is a
Pledges row's action or its bulk bar: full scope, keyed and not
fresh-gated. Every action can be changed again, Entered by hand too
([undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage),
[#1840](https://github.com/epiphany40223/parishkit/issues/1840)), so none asks first and none takes `--yes` ([#1893](https://github.com/epiphany40223/parishkit/issues/1893));
`back_to_review` of a terminal stage needs `--note`, as on the page. It checks the page's admission first, so a
Ministry leader is `denied` before any input, and refuses a choice
the page could not post (more than 100 pledges, an Edit of more than one, a
note over 2,000 characters, or an Edit value the Family form would refuse)
before any transaction. In the page's command scope it checks the current
campaign as the page does (one without Financial stewardship is
`not_available`), finds every item as a Live response of it (any other is
`not_available`), and builds the `WorklistDecision` the page would
post (one item with the key itself, several as the bulk bar with each item's
key derived from it) for the page's `pledge_review.PledgeDecisions`, so every
rule is the page's, in Python and in the SQL guard of the
[financial stream](../review-pipeline/spec.md): the role, the item's version,
the actions its stage offers, a note to undo a terminal stage (reopening
an ignored pledge takes an optional one, #1889), and an Edit's amount and frequency checked as the Family form checks them. The command takes no share methods: its Edit keeps the share methods in force (an earlier Edit's still in force for a pledge above zero, else the Family's own; [#2177](https://github.com/epiphany40223/parishkit/issues/2177)). All or
none: an item someone decided first, or that the Family answered again since,
is `stale_version`; anything else refused is `invalid`, an Edit value at its
option (`amount`, `frequency`) with the service's static reason, never the
value. The service records `pledge_review_updated` for each row, with the
session's user as the actor, and the command `admin_cmd_pledges_decide` once
in the same transaction, only for a new key: a repeat with the same
pledges, decision and Edit value returns the recorded rows (`created`
false), and any other use of the key (other pledges, another decision or
another value; matched against the key itself and each pledge's key
derived from it) is `invalid`, so one key never records two decisions. It prints each recorded row's `id`,
`item_id`, `sequence`, `action`, `decision`, `entered` and `created_at`,
never the amount, the note or the Family.

The report email commands
([#1786](https://github.com/epiphany40223/parishkit/issues/1786)) are
defined with the page in the
[report emails command line](../report-emails/spec.md#command-line). They
replaced the digest commands of PR 8d (`digest list`, `digest daily`,
`digest weekly` and `digest weekly-request`), which are removed with no
aliases; `report-email copy` reads the saved copies those commands read,
through the same page functions (`digest_views.retained_document`,
`weekly_views.retained_context`) for a copy made before the conversion.

The Family-level export commands (PR 8e) are the export forms of the
financial report, the information queue and the Ministry report (its
export), through the forms' own services, so each
creates the same export record and `export_requested` event as the page,
plus `admin_cmd_export_<kind>` when it created one. Each admits as its
page's form post does, with the page's capability, so it needs a full-scope
session. Creating a financial export is one of the
[fresh-gated actions](#fresh-gated-actions-from-the-command-line), so
`export financial` calls the caller-aware `sign_in_instant` once admitted.
The rows reach only the file, fetched with `export fetch`; the command
prints the `export status` document. Filters are the page's, given as
`--filter NAME=VALUE`, read once the reader is admitted, as on the page; a
search (and a page or page size) is refused, since a search's text would name a
Family in the shell's history and the process list (a default, pending
Administrator confirmation).

`export directory` and `export postal` (PR 8f) are the Active parishioner
family directory's export form, for the Family-code directory and the
mail merge, through
its own service, `create_directory_export`. As on the page, the mail merge
always uses reach `mail` ([mailing columns](../reports/spec.md#mailing-columns)),
so `export postal` accepts `--filter reach=mail` or `reach=any` and refuses
any other reach as a usage error (exit 2) before it prompts, rather than
quietly exporting another list. The service holds the code MAC
keyring's inventory steady while it binds the selection, so this process
loads that one keyring (`family_code_mac`), and only for these commands
and only for a new request: a repeated request key runs the service's own
admission (the Family codes capability and the campaign's gates) inside
its export lock and is answered from the existing record, compared as the
service compares it, without reading a key. The keyring's credential
receipt must equal the one the running web published, as for the signing
keyring, and the file must be readable, or the command is
`credential_mismatch` (exit 2) before anything changes; an inventory that
is not current, or a key rotation holding the key lock, is `unavailable`
(exit 3). The codes are decrypted by the worker into
the file, never in this process. `--filter` refuses a search and an exact
Family code, which would put a name or a code in the shell's history. Both
are [fresh-gated](#fresh-gated-actions-from-the-command-line), as
`export financial` is: each asks at the prompt, then calls `sign_in_instant`
inside its export lock, for a repeated key too, as the page does.
`--filter mode=testing` exports the campaign's Testing rehearsal, as the
directory does in Testing mode ([Testing responses](../reports/spec.md#response-filters))
([#933](https://github.com/epiphany40223/parishkit/issues/933)): the
Response choice and response columns read the rehearsal active when the
command runs, since there is no page whose rehearsal it could pin, and the
file and its audit say Testing. Testing is for Administrators only, as on
the page, which shows it to Administrators while the site is in Testing
mode. Command-line sessions are Administrator sessions, so a user who is
no longer an Administrator has no usable session (exit 5); the export
service also refuses a non-Administrator, so a Staff member could not
export Testing through it even if one could reach it. With no active
rehearsal the command is `stale_version` (the page's 409) and nothing is
made.
The exact daily export commands (PR 8h) are the latest-data export and its
status page, through the services the page used
(`reports.exact_services`); since
[#1537](https://github.com/epiphany40223/parishkit/issues/1537) the Response
dashboard offers no latest-data form, so `export exact create` is the only
way to request one. `export exact create` freezes the current
campaign's inputs (`--scope`, `--format`, `--timezone`, keyed), `export
exact status` is the status page's passive read with no view event, as the
page records none, `--watch` following it until the calculation has handed
off and its file settled (or it failed or was cancelled), and `export exact
cancel` and `export exact retry` are its buttons, before or after the
handoff, as the page delegates them. Each change admits as the page's form
post does and runs in the export lifecycle's command scope, recording the
services' own events and, when it made the change,
`admin_cmd_export_exact_<verb>`. Once handed off, `export exact status`
names the `export_id` that `export fetch` saves. The response lists'
downloads were removed with their pages (#933), and the directory's export
covers them.

`export limitations` ([#463](https://github.com/epiphany40223/parishkit/issues/463),
PR 8h's second part) is the Limitations report's in-memory download,
streamed as `export census` is, with the same document (`campaign_id`,
`file_name`, `content_type`, `format`, `timezone`, `size`, `sha256`,
`count`) on standard error. It needs a full-scope session and is neither
prompting nor fresh-gated, as the page's action is not privileged. It
admits as the download does (`limitation_views._principal` with `export`:
`CAMPAIGN_REPORT` and `REPORT_EXPORT`, so Administrators and Staff, never a
Ministry leader), passively and then recording activity as the download's
post does, and reads through the shared report read and the page's
`LimitationsQuery` (`--show`, the page's Show menu, without its search) and
`limitations_report`. `--format csv|xlsx|pdf` and `--timezone` are checked
by the page's own `limitation_views.export_choice` and written by the
page's own `limitation_views.export_body` (both of which the page now
calls), so its files are the page's; it has no command-only format, as no
command acts on a row. It records the page's `talents_report_exported`
(the name kept from Talents and limitations, #970) with the page's count
(the Member and Family rows the read returned, before the download's
Stage keeps the file's rows, as the page counts them since #1685) and the
audit fields of #752
(`search_used`, always false, `report_filter` and, when no refresh promoted
another snapshot during the read, `snapshot_id`), and no `admin_cmd_*`
event. The name and `--show` without the search are
defaults pending Administrator confirmation; the
[operator guide](../../../guides/stewardship-admin-automation.md#limitations-download)
lists them.

**Additional information and Limitations decisions.** [#1735](https://github.com/epiphany40223/parishkit/issues/1735) brings the two review worklists of
[#1685](https://github.com/epiphany40223/parishkit/issues/1685) to the command line, as
[#1733](https://github.com/epiphany40223/parishkit/issues/1733) does Pledges to enter, through each page's own pieces so
the two cannot drift.

- **Counts by stage.** `report limitations [--stage
  to_review|to_handle|ignored|handled|all]` reads the page's
  `limitations_report` as before and, through the page's own
  `limitations.at_stage`, prints `cannot_serve` and `cannot_attend` at the
  stage (`all`, the default, keeps the earlier summary), with `stage` and
  `stages`, every answer by stage, zeros included. `report information
  --stage to_review|to_handle|ignored|handled|history|all [--start --end
  --zone]` (the dates are the command's own; the page has none, #1888)
  counts the worklist instead of the old queue filters (combining
  it with `--disposition`, `--needed` or `--completed` is `invalid`):
  `matching` is the requests at the stage, as the page's
  `information_worklist.requests` places them, and `stages` every stage's
  count, History's too; without `--stage` the command is unchanged and
  both are null. Both record their page's view events, as before.
- **Files.** `export limitations` takes the page's download Stage
  (`--stage`, Every stage by default, as the page's own download) and
  `--format jsonl`, the command's own format as `export census`'s: one
  object per answer, the CSV's cells under fixed keys with the answer's
  `kind`, plus `item_id` (the page's answer id, `m<Family DUID>-<Member
  DUID>`, `p<Family DUID>-<local id>` or `f<Family DUID>`), `version` and
  `actions` (the decisions the reader may record now, empty while other
  campaign work holds the campaign). `export information --stage S` queues
  the page's complete export with the follow-up filters the worklist's
  export pane posts for that Stage
  (`information_worklist.EXPORT_FILTERS`, and its `sort=name` unless a
  `--filter sort=` is given); the stage and a `--filter` for
  `disposition`, `needed` or `completed` together are `invalid`.
- **Information ids.** `information list [--stage S] [--start --end
  --zone]` is the Additional information worklist's rows as identifiers
  only, as `followup information-show` prints one request: each request's
  `item_id`, `version`, `stage`, `decision`, `disposition`,
  `submitted_at`, `decided_at` and `actions`, never the Family, its words
  or the Staff notes. It admits passively with the page's
  `information_views._principal`, reads through the shared report read and
  the page's `requests`, and records the page's `information_viewed`
  (started, then succeeded or failed). The content stays on the page and
  in `export information`.
- **Decisions.** `limitations decide` and `information decide` take
  `--action accept|ignore|back_to_review|handled`, `--item ID:VERSION`
  (up to 100, each once), `--note TEXT|-` and `--request-key`. Each
  checks its page's admission first (a Ministry leader is `denied` before
  any input or prompt) and refuses before any prompt a choice the page
  could not post (too many items, a malformed item id, a note over 2,000
  characters or with text the page refuses). Every action can be changed
  again, Handled too
  ([undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage),
  [#1840](https://github.com/epiphany40223/parishkit/issues/1840)), so none asks first and none takes `--yes` ([#1893](https://github.com/epiphany40223/parishkit/issues/1893));
  `back_to_review` of a Handled item needs `--note`, as on the page. In the page's command
  scope it checks the current campaign as the page does, finds every item
  in it (a request that is not a Live one of the campaign, or an answer
  whose Family is not in it, is `not_available`), and builds the
  `WorklistDecision` the page would post (one item with the key itself,
  several as the bulk bar, each item's key derived from it) for the
  page's `InformationDecisions` or `LimitationDecisions`, so every rule is
  the page's, in Python and in the SQL guard of migration 0126: the role,
  the version, the actions the stage offers, and a new note to undo a
  Handled item (`invalid` at `note` otherwise), as the page's Back to
  review asks for one; reopening an Ignored item takes an optional note
  ([#1889](https://github.com/epiphany40223/parishkit/issues/1889)). All or none: an item someone decided first, or
  that the Family answered again since, is `stale_version`. The service
  records `information_updated` or `limitation_reviewed` for each item,
  with the session's user as the actor, and the command
  `admin_cmd_information_decide` or `admin_cmd_limitations_decide` once
  in the same transaction, only for a new key: a repeat with the same
  items and decision returns the recorded rows (`created` false), and any
  other use of the key (other items or another decision, matched against
  the key itself and each item's key derived from it) is `invalid`, so
  one key never records two decisions. `information decide` prints each
  revision's `id`, `item_id`, `expected_version`, `decision`,
  `follow_up_needed`, `followed_up` and `created_at`; `limitations
  decide` prints each review's `id`, `kind`, `expected_version`,
  `decision` and `created_at` in the order the items were given, without
  the item id, which names the Family's DUID. Neither prints a note.

`followup information-update` keeps its follow-up flags until #1688
renames the commands; `information decide` is the worklist's Ignore,
which the flags cannot record.

`export census` ([#463](https://github.com/epiphany40223/parishkit/issues/463))
is the Census changes page's in-memory download, streamed as `logs export`
is: the file alone on standard output, its document (`campaign_id`,
`file_name`, `content_type`, `format`, `timezone`, `size`, `sha256`,
`count`) on standard error. It needs a full-scope session and is neither
prompting nor fresh-gated, as the page's action is not privileged. It
admits as the download does (`census_change_views._principal` with
`export`: the census capability and `REPORT_EXPORT`, so Administrators and
Staff, never a Ministry leader), passively and then recording activity as
the download's post does, and reads through the shared report read and the
page's `CensusQuery` (`report census`'s filters, without the search) and
`census_changes`. `--format csv|xlsx|pdf` writes the page's own file
through the page's writer (`census_change_views.export_body`, which the
page now calls), with `--timezone` for its times. `--format jsonl` is the
command's own format, offered only on the command line: per row, the page's
columns with the same text under fixed keys, plus `proposal_id` and
`version`, which `census resolve` takes and the page's files leave out
(a recorded exception in
[downloaded files](../ui-conventions/spec.md#downloaded-files)), and
`actions`, the outcomes the reader may record on the row from its state and
their capabilities, and `reviews`, the decisions `census review` may give
it (an Administrator's, on an Automatic row only), and `editable` and
`resolvable` (true or false), whether `census edit` and `census
resolve-conflict` may act on it ([#1434](https://github.com/epiphany40223/parishkit/issues/1434); a resolution is not one of the `reviews`), all empty or false while
other campaign work holds the campaign (the page's own check,
`admit_campaign(..., mutating=True)`, made once per export). It records the
page's `census_changes_exported` with the rows in the file, and no
`admin_cmd_*` event, as `logs export`. The `jsonl` format and its keys are
defaults pending Administrator confirmation; the
[operator guide](../../../guides/stewardship-admin-automation.md#census-changes-download)
lists them.

`export family-timeline FAMILY_RECORD_ID [--mode production|testing]` (PR
8g) is the Timeline page's export form, the
[timeline export](../reports/spec.md#timeline-export) of its frozen
migration: the same service (`timeline_exports.create_timeline_export`), the
same record, `export_requested` and `admin_cmd_export_family_timeline`,
with the page's role check (Administrators and Staff since #1799; an
automation session is an Administrator's). The id is the Family's campaign
record id, the opaque id in the page's address; a Family of another campaign is
`not_available`. The file can hold the Family's code, so it is
[fresh-gated](#fresh-gated-actions-from-the-command-line), as on its page:
it asks at the prompt, then calls `sign_in_instant` in the export lock. The
file is fetched with `export fetch`. The page shows Production records only
since [#1570](https://github.com/epiphany40223/parishkit/issues/1570), so
`--mode testing` is refused as `invalid` (exit 1) and `--mode production`,
the default, is kept for scripts that pass it.

The export lifecycle commands work on any report export the Administrator
may see, through the functions the export pages use
(`reports.export_services`, and `export_views.prepare_download` for the
download), so an export requested on a page is followed and fetched from
the command line and the other way round. Their files follow the
[point-in-time](../operations/spec.md#point-in-time-exports) rule's download
window, so there is no `export regenerate`; it was removed with the page's
Regenerate ([#1398](https://github.com/epiphany40223/parishkit/issues/1398)).
`export status` admits passively
like the status page (any session) and records nothing, as the page
records nothing. `export create` (the Response dashboard's form, for the
generation its `--fact-set` names), `export comparison` (the Campaign
comparison page's download form, for the current campaign on `--day`),
`export cancel` and `export retry` admit as the pages' form posts do, so
they need a full-scope session; each records the page's own events and,
only when it made the change, its `admin_cmd_export_*` event, keyed as the
page's form is. `export download --stream` admits as the download does, consumes the
page's one-use grant and streams the stored file under the page's campaign
read guard and fresh check, recording the page's `export_downloaded`
events (opening, then succeeded or failed) and no `admin_cmd_*` event, as
`logs export` does. The guard runs on the command's own web connection with
the deployment's download lifetime rather than a download pool slot (a
default, pending Administrator confirmation, as are the fetch location
above and `--fact-set` naming the generation). The
[operator guide](../../../guides/stewardship-admin-automation.md#report-exports)
lists the fields and refusals.

#### Update ParishSoft commands

The [Update ParishSoft](../reports/spec.md#update-parishsoft) page's
four steps are commands
([#528](https://github.com/epiphany40223/parishkit/issues/528),
[#1755](https://github.com/epiphany40223/parishkit/issues/1755)).
They were specified as `publish-*`; decision 7 of the
[review pipeline](../review-pipeline/spec.md#decisions) renames them
`update-*`, with no aliases. Each checks the Administrator's
`PUBLISH_CENSUS` first, so Staff are `denied` before anything is read, then
runs the page's own checks and service; the writes run in the page's
command scope (the work transaction, the command session's row locked and
the admission repeated around the effect). While the
`parishsoft_publication` setting is off (the command line reads the web
service's own setting, from the same deployment file) every one of them is
`not_available` with the page's `publication_off`, and nothing is queued.
The page's reason code travels in the document as `error.reason`, and in
the refusal log as on the page: a plan that changed, expired or was
superseded (`publication_plan_changed`, `publication_plan_expired`,
`publication_plan_superseded`) is `stale_version`; nothing to check, nothing
to write or every Member finished (`publication_nothing_approved`,
`publication_nothing_to_write`, `publication_finished`) is `invalid`; any
other reason (the switch off, Testing mode, a held campaign, an update
running, stopped or still writing these changes, a check under way) is
`not_available`. Once the page's checks pass, a request key one of these
commands already used for another plan, other counts or another
Administrator is `invalid`. A repeat of a request key that already
confirmed or retried the named plan returns what it recorded, even once a
newer check exists, so a key recovers an unknown outcome (exit 6); a new
key acts only on the newest plan. They print ids, versions, counts, outcomes and times, never a
value, name or note; the values stay in `export census`.

None of them takes `--watch`: a [watch](#watching-progress) is a passive
read, the only kind the host wrapper may interrupt. Each write prints its
task, which `task show TASK_ID --watch` follows; `census update-plan` then
shows the plan or the run's outcomes.

- `census update-check [--request-key KEY]` is Check ParishSoft:
  `request_preflight`, keyed (a version 4 UUID, as the page's), so a repeat
  with the same key returns the same check and records nothing new. It is
  not fresh-gated and does not prompt, as the page asks nothing. Like the
  page's button, a new key passes the page's gate first
  (`census_publication.check_gate`): something Ready to update, no update
  run unfinished or stopped, and the campaign free; the command checks this
  itself, because the preflight service does not. It prints `created`, the
  `request_key` and the preflight `task` (`id`, `state`), and records
  `admin_cmd_census_update_check` with the service's
  `census_publication_preflight_requested`.
- `census update-plan [PLAN_ID]` reads the current campaign's newest plan,
  or the one named (another campaign's or an unknown one is
  `not_available`), through the page's own read
  (`census_publication.plan_view`) under the campaign read guard, from a
  session of any scope: what waits (`waiting`), whether Check ParishSoft is
  available (`check`, with its reason), whether a check is under way, and
  the plan (null before the first check): its id, who checked (their
  user id) and when, whether it was made in Testing mode, its counts, when
  its hour to be confirmed in ends and whether it has, whether it is
  confirmed, its latest run task's id and state, whether the final refresh
  is still running, and what the page offers (`update`, `rerun` or
  nothing, with its reason when unavailable and the Members a rerun would
  try). It lists one row per field row the page's table shows (proposal id
  and the version the plan recorded, field, Member DUID and outcome, which
  once run is the Member's result), and how many the table leaves out. It
  records the page's `census_publication_viewed` with the number of rows.
- `census update-confirm PLAN_ID [--request-key KEY]` is Update's Apply.
  Before prompting it refuses a plan that is not the campaign's newest
  (`stale_version`, `publication_plan_superseded`), through the page's own
  helper (`census_publication.newest_plan_check`), since no service or SQL
  guard checks it, and then whatever the page would not offer
  (`census_publication.offer`). It prompts
  ([command-line confirmation](#command-line-confirmation)) with the plan's
  counts and the page's sentences, answered `yes`, then, in its command
  scope, checks the same again, refuses counts that differ from those it
  asked about (`publication_plan_changed`), and calls `confirm_and_publish`
  with those counts and the command session's sign-in. It is
  [fresh-gated](#fresh-gated-actions-from-the-command-line): a full-scope,
  live automation session runs it, as the confirmation's SQL guard
  (migration 0087, without the sign-in age since 0114) accepts. The
  service records `census_publication_confirmed`, and the command
  `admin_cmd_census_update_confirm` in the same transaction, once per key;
  a repeat with the same key returns the same confirmation and run. A
  database refusal is worded as the page words it
  (`census_publication.confirm_refusal`). It prints `created`, the
  `request_key`, the `plan_id`, the `confirmation` (`id`, `created_at` and
  the counts) and the run `task`.
- `census update-rerun PLAN_ID [--request-key KEY]` is Run again:
  `rerun_publication`, keyed by the request key as its command id. As on
  the page it applies only when the plan's run task ended without
  completing and a Member has no final outcome; a Failed Member is finished
  and needs a new `update-check`. It prompts with the number of Members
  the run did not finish, as the page's dialog asks, and records
  `admin_cmd_census_update_rerun` with the service's
  `census_publication_rerun_requested`; a repeat with the same key returns
  the same retry. It prints `created`, the `request_key`, the `plan_id` and
  the retry's `task`.

`update-confirm` and `update-rerun` are prompting commands and join the
host wrapper's `PROMPTING` list. The three new `admin_cmd_*` types join the
other update types in their
[activity group](../admin-portal/spec.md#activity-groups).

### Operations

| URL names | Command or exemption |
| --- | --- |
| `background`, `background_tasks`, `background_task` | `task list`, `task show` (PR 3a) |
| `retry_family_preparation`, `retry_report_email` (which replaced `retry_daily_digest` and `retry_weekly_digest`, #1786), `retry_export_cleanup` | `task retry` (PR 9a) |
| `deliveries`, `delivery`, `delivery_resolve` | `delivery list`, `delivery show`, `delivery resolve` (PR 9b), `delivery resend` (PR 9c) |
| `delivery_refusals`, `delivery_refusal`, `delivery_refusal_clear` | `delivery refusals`, `delivery refusal-show` (PR 9b), `delivery refusal-clear` (PR 9c) |
| `delivery_bounce_report` (#806 slice 4) | `delivery bounce-report` ([#1211](https://github.com/epiphany40223/parishkit/issues/1211)) |
| `system`, `system_health`, `system_health_status` (ADM-13) | `system health`, `system health --watch`, counts and states only |
| `system_health` POST, Take a backup now (ADM-13 PR 3b) | `system backup-now [--request-key UUID]` (fresh-gated, always prompts); its progress is `system health` `backup_request`, with `--watch` |
| `system_health` POST, Clear the halt (ADM-13 PR 4a, its button in 4b) | `system mail-clear-preview` (the page's preview: the halt, the waiting and unsettled `delivery_unknown` Family emails by count and message id, whether delivery is paused, and the mailbox check, which it requests when none is live and waits up to two minutes for; with `preview.token` while the halt can be cleared), `system mail-clear --token …` (always prompts; no recent sign-in, #1547); its effect is `system health`'s mail senders, with `--watch` |
| `system_health` POST, Accept this change once (ADM-13 PR 5b, 5c) | `system refresh-accept-preview` (the page's preview: every recorded count, the example Family DUIDs without names, and `preview.token`), `system refresh-accept --token …` (fresh-gated, always prompts with the page's tick box); its effect is `system health`'s `drop_acceptance`, with `--watch` |
| `system_health` POST, Turn off debug logging (ADM-13 PR 6b) | `system debug-off [--request-key UUID]` (fresh-gated, always prompts); its effect is `system health`'s `debug_switch` and each process's `debug_logging`, with `--watch` |
| `system_health` POST, Allow debug logging again (ADM-13 PR 6c, Testing only) | `system debug-allow [--switch UUID]` (fresh-gated, always prompts, refused in Production); its effect is `system health`'s `debug_switch` |
| `source_form` ([#774](https://github.com/epiphany40223/parishkit/issues/774)) | `report source-form`, counts and DUIDs only ([#463](https://github.com/epiphany40223/parishkit/issues/463)); the host's `pk-stewardship source-form-check` lists the same Families |
| `parishsoft_fixes` ([#1011](https://github.com/epiphany40223/parishkit/issues/1011)), `parishsoft_fixes_status` (its passive status fragment, [#1859](https://github.com/epiphany40223/parishkit/issues/1859)) | `report data-to-fix`, section counts only, as [Data to fix in ParishSoft](../admin-portal/spec.md#data-to-fix-command-and-downloads) describes |

`report source-form` is System health's Families the form cannot open
list, through the page's own functions (`source_form_views._principal`,
its current-campaign read and `reports.source_form.blocked_families`
inside the campaign read guard): Administrators only, as the page, with
any session scope. It prints `campaign_id` (null without a current
campaign, with counts of 0 and no rows), `eligible`, `families` and one
row per finding (`family_duid`, `member_duid`, `field` in the page's
words), never the Family name the page shows or a Member value, and
records the page's `source_form_viewed` with the number of Families
listed (`failed` with 0 when a begun read fails). A missing configuration
row is `not_available`; a check that cannot run now is `unavailable`.
Leaving out the Family name and printing `field` in the page's words are
defaults, pending Administrator confirmation. The
[operator guide](../../../guides/stewardship-admin-automation.md#reports)
lists the fields.

`report data-to-fix` is Data to fix in ParishSoft through the page's own
functions (`data_to_fix_views._principal`, its configuration and
current-campaign read, and `read_sections`, which calls each section's
existing read): Administrators and Staff, as the page, with any session
scope. It prints `campaign_id` (null without a current campaign) and
`sections`, one member per section the reader's role may see, each a
`count` (with `families` for refused addresses) or `unavailable` with the
page's reason; a section that cannot count never fails the command. It
records the page's `data_to_fix_viewed` with the total printed. A restore
under review is `unavailable`. The
[operator guide](../../../guides/stewardship-admin-automation.md#reports)
lists the fields.

`system health` covers the page, its fragment and `/admin/system/`
(ADM-13 PR 2b), and `system backup-now` (ADM-13 PR 3b) is Take a backup
now: it shows the page's preview at the prompt, records the request with
the page's `request_backup` (the request's guard admits the command session) and records `backup_requested` and
`admin_cmd_system_backup_now`. `system debug-off` (ADM-13 PR 6b) is Turn off
debug logging, the same way: the page's preview at the prompt, the switch
set with the page's `turn_off_debug` (the switch's guard admits the command
session), recording `debug_logging_turned_off` and
`admin_cmd_system_debug_off`. `system refresh-accept-preview` and `system
refresh-accept` (ADM-13 PR 5b) are Accept this change once, as `artwork
remove-preview` and `artwork remove` are their page's review and Apply: the
preview prints the page's counts, its example Families' DUIDs (never their
names, PR 5c) and its signed binding, and changes and records nothing; the confirmation takes that token, prompts with the counts
that fell too far and the page's tick box, records the acceptance with the
page's `accept_change` (the acceptance's guard admits the command session) and asks for a full refresh, recording `source_drop_accepted`
and `admin_cmd_system_refresh_accept`. The other ADM-13 rows name routes and
`admin_cmd_system_debug_off`. `system debug-allow` (ADM-13 PR 6c) is
Allow debug logging again, in Testing only: the page's preview at the
prompt (refused before it in Production or while no switch is set), the
switch cleared with the page's `allow_debug` (the guard admits the
command session), recording `debug_logging_allowed` naming
the switch and `admin_cmd_system_debug_allow`. `--switch` names the switch
cleared, so a repeat returns it. The other ADM-13 rows name routes and
commands that do not exist yet: each action, its route and its command land together in their
own ADM-13 pull request (PR 3 to PR 6); ADM-11 PR 5, which lets automation
run fresh-gated actions, has landed. The ADM-13 action routes will be
POSTs to the [System health](../admin-portal/spec.md#health-actions) page,
`system_health_status` is its passive status fragment, and `system`
(`/admin/system/`) only redirects to it.

`task retry TASK_ID [--request-key UUID]` (PR 9a) is the task page's
**Retry**, through the page's own functions in `jobs.task_retries`; the
task's stored type selects which of the four retries runs, and a task the
page offers no retry for, or an unknown task, is `not_available`. No retry
is a privileged action or asks for a typed value, so it waits for no PR 5. It
admits as the page's form post does (`BACKGROUND_WORK`, recording activity,
so it needs a full-scope session) and runs in the page's command scope (the
work transaction, the command session's row locked, the Administrator
rechecked before and after the effect), where it records
`admin_cmd_task_retry` only when it creates the retry. The request key is
the page's `command_id` (an export cleanup's `request_key`), so a key
crosses between the page and the command line, and a repeat returns the
original retry. A run that is no longer the latest failed run of its chain
is `stale_version` (the page's 409). Keys are bound within a task's retry
chain, as for the page: a key another Administrator used for this run is
`invalid`, one used for another run of the chain, whoever used it, is
`stale_version` (`invalid` for an export cleanup), and a key used only in
another chain is a new key. An `outcome_unknown` document carries the key
as `error.request_id`. A retry is in no row of the
[notifications](#notifications) table. The new run takes the retry
services' own correlation ID, not the invocation's; the command event and
the run's `retry_command_id` (the key) join them.

The delivery commands (PR 9b) read through `jobs.delivery_reads`, the
functions the Sent mail and Refused addresses pages use, and record the
pages' `delivery_viewed` event. Their documents follow [personal data on the
command line](#personal-data-on-the-command-line): a delivery has its
metadata only (no recipient address, Family DUID or Family id; a
`delivery list` row adds `refused`, the count of its unresolved refused
addresses that Sent mail marks, from the page's own query, #1004), a
resolution note only its time and action, and a refusal only its id, time,
resolution and the source version to verify; a DUID, an email address, a
delivery ID or part of a name is accepted as `delivery list --recipient`
input, never echoed in the document
([#1562](https://github.com/epiphany40223/parishkit/issues/1562)). A
DUID- or address-filtered read still links that Family to its delivery or refusal facts
(counts, states, times); that is intended, for sessions only Administrators
approve, as on the pages. `delivery show` lists in `actions` what the page
offers: `resend` is `delivery resend` (PR 9c), and each other action is a
`delivery resolve` action. It also reports the page's question model
([#1563](https://github.com/epiphany40223/parishkit/issues/1563)):
`outcome` (`delivered`, `still_sending`, `needs_resolution` or
`cancelled`, as the [outcome panel](../admin-portal/spec.md#outcome-panel)
picks it) and `choices`, each answer the panel offers with its `choice`,
the `action` it maps to and `unavailable`, the reason code that
[resolution questions](../admin-portal/spec.md#resolution-questions)
lists (null when the answer is allowed), so a script can follow the same
questions; an allowed choice's action is always in `actions`. A check or uniqueness refusal from the database
(SQLSTATE 23514 or 23505) during `task retry`, `delivery resolve`,
`delivery resend` or `delivery refusal-clear` is `stale_version`, as the
pages answer 409. A resend of a Family email of a
[stopped send](../admin-portal/spec.md#stop-this-send) (`retry_failed`,
`retry_unsent` or `resend`) is `stale_version` with the page's reason
`send_stopped` and its words as `message` ([#531](https://github.com/epiphany40223/parishkit/issues/531); a default, pending the
Administrator's decision). A resend of a reminder the Family skips, its
invitation having reached it after that reminder's time
([Reminders already sent](../background-processing/spec.md#reminders-already-sent)),
is refused the same way with the reason `invitation_after_reminder`. The
refusal's detail is its own verb,
`delivery refusal-show` (a default, pending Administrator confirmation).
`delivery resolve` is the delivery page's resolution form in the page's
command scope, keyed by its `command_id`, recording
`admin_cmd_delivery_resolve` when it creates the resolution. The command
scope's work transaction takes the work-order lock before the key is checked,
so two sessions sending one key at once are serialized: the second sees the
first's committed record, returns it with `created` false and records no
second command event
([#1222](https://github.com/epiphany40223/parishkit/issues/1222)). It
settles an operational or security notice, or a Ministry leader email, as
the page does, with the answers the
[resolution questions](../admin-portal/spec.md#resolution-questions) allow
for one
([#2295](https://github.com/epiphany40223/parishkit/issues/2295),
[#2300](https://github.com/epiphany40223/parishkit/issues/2300)). Two page
actions need a ticked acknowledgement, which PR 9c asks for at PR 5b's
[prompt](#command-line-confirmation) (the page's words, then `yes`, or
`--yes`) before any transaction opens. They are separate verbs, not more
`delivery resolve` actions, so that only they prompt and a `--note -`
resolution needs no `--yes` (a default, pending Administrator confirmation).
`delivery resend` is the duplicate-risk **Resend** of a delivery whose
outcome is unknown: `delivery resolve`'s path with the action `resend` and
the acknowledgement passed as ticked, recording `admin_cmd_delivery_resend`.
`delivery refusal-clear` ("I verified this address") calls the page's
`clear_recipient_refusal` in the same command scope with the source version
from `delivery refusal-show`, keyed by its `command_id`, recording
`admin_cmd_delivery_refusal_clear` when it creates the clearance; its
document is the clearance's ids, verified source version and time, never the
note. A cleared refusal or a source version no longer current is
`stale_version`, an unknown refusal `not_available`, and a key used with
another intent `invalid`. Neither adds schema. A retry (`retry_failed`,
`retry_unsent`) or resend re-prepares the email as the page does; for a
Family email that needs the Family keyrings, which the command loads only
then (see [process admission](#process-admission-and-database-login)).
Preparation reads the Family's current code and link and writes no
credential, so emailed codes and links stay valid. A repeat of the key
returns the receipt before any preparation, and a retry or resend with
another key on the version already retried is `stale_version`, so one key
never prepares or sends twice.

`delivery bounce-report MESSAGE_ID --address ADDRESS --note TEXT|-`
([#1211](https://github.com/epiphany40223/parishkit/issues/1211)) is the
Mail message page's [Report a bounced
address](../admin-portal/spec.md#mail-message-page) (#806 slice 4). The
page's tick ("I saw a bounce message for this address from this email") is
asked at the prompt, as for `delivery refusal-clear`: a report is not
fresh-gated and clearing undoes it, so the prompt follows the page's
acknowledgement, not irreversibility. It admits as the page's post does and calls the page's `report_recipient_bounce` in the same
command scope, so the service's Administrator check, the web-only definer
`stewardship_report_recipient_bounce_v1` and the refusal guard decide as for
the page, keyed by its `command_id` (the refusal's id) and recording
`admin_cmd_delivery_bounce_report` when it creates the report. The address
is input only: it is trimmed and lower-cased (the form the page offers), and
no document prints it or the note; the document is the refusal's `id`,
`message_id`, `kind` and `created_at`. There is no read of an email's
reportable addresses, because that list names recipients; the Administrator
takes the address from the bounce message. An address already set aside, an
email that is not a delivered Production Family email, or an address the
email was not sent to (the guard's check refusal) is `stale_version`, an
unknown email `not_available`, and a key used with another intent `invalid`.
`delivery refusals` rows and `delivery refusal-show` carry each refusal's
`kind` (`provider` or `reported_bounce`). No schema is added.

### Users and follow-up

| URL names | Command or exemption |
| --- | --- |
| `users` | `users list` (#952 slice 2); its Apply is `users confirm` (#952 slice 5); the interim page's Upgrade preview panel was `users preview-upgrade` (#952 slice 2), which stays |
| `user_new`, `user_edit`, `user_delete` | `users preview`, `users confirm` (#952 slice 5): a change document adds, changes or deletes users, including the [high-impact changes](#high-impact-changes) |
| `user_name_suggestions` | Covered by `users preview` (#952 slice 5): a new user in the change document without a `name` gets the [default from ParishSoft](../admin-portal/spec.md#name-from-parishsoft), which the preview shows; the other suggested Member names are only counted, under the [personal data](#personal-data-on-the-command-line) rule. Each such lookup is audited and counts toward the Administrator's 60 lookups an hour; past that the preview is `unavailable`. The lookup definer checks the command session itself, so a session it refuses (ended, begun before a recovery, or no longer an Administrator's) is `session_ended` |
| `user_leader_import`, `user_leaders_status` (the leaders section's passive status, [#1863](https://github.com/epiphany40223/parishkit/issues/1863)) | `users import-leaders --preview`, `users import-leaders --confirm` (#952 leaders slice) |
| `user_leader_emails` | `users email-leaders --preview`, `users email-leaders --confirm` ([#1622](https://github.com/epiphany40223/parishkit/issues/1622)) |
| `user_timeline` | `users timeline --user ID [--kind K] [--from DAY] [--to DAY] [--zone ZONE]` ([#1866](https://github.com/epiphany40223/parishkit/issues/1866)); see below |
| `user_rules`, `rule_apply`, `rule_base`, `rule_request` | Retired by #952: removed with the rule tables and autosave when the users commands land; no rule commands are built |
| `chair_confirmations`, `chair_reviews`, `assignments` | Retired by #922: removed with Ministry assignments and Chairperson flows; no commands are built |
| `security_event_acknowledge`, `critical_events_acknowledge` | `events list`, `events acknowledge` ([#463](https://github.com/epiphany40223/parishkit/issues/463)); see below |
| `ministry_followup_item` | `followup show REQUEST_ID` ([#463](https://github.com/epiphany40223/parishkit/issues/463) PR 11a; see below) |
| `ministry_followup_update` | `followup update REQUEST_ID` (PR 11a; see below); follow-up has no assignment ([#552](https://github.com/epiphany40223/parishkit/issues/552)) |
| `ministry_followup_bulk` | `followup bulk` (PR 11a; see below), the queue's bulk outcome ([#1131](https://github.com/epiphany40223/parishkit/issues/1131)), through the same `workflows.followup` service |
| `information_update` | Retired by [#1685](https://github.com/epiphany40223/parishkit/issues/1685): the request page has no Save, and decisions are made on the Additional information worklist. `followup information-update ITEM_ID` ([#463](https://github.com/epiphany40223/parishkit/issues/463) PR 11b; see below) stays, through the same `responses.information` service, until #1688 renames the commands; the worklist's own decisions are `information decide` ([#1735](https://github.com/epiphany40223/parishkit/issues/1735)) |
| `ministry_followup_export` | The queue's Export these requests ([#1157](https://github.com/epiphany40223/parishkit/issues/1157)), the follow-up queue's filtered set with each Member's contact details: `followup export [FILTERS] [--format F] [--timezone Z]` ([#463](https://github.com/epiphany40223/parishkit/issues/463) PR 11c; see below), the page's download through the page's own writer (`ministry_followup_exports.export_body`) |
| `ministry_followup_roster` | A resolved join or leave's Entered in ParishSoft tick ([#528](https://github.com/epiphany40223/parishkit/issues/528)), one at a time or several from Ministry requests' To enter by hand Stage ([#879](https://github.com/epiphany40223/parishkit/issues/879); Roster changes to enter, where they were, was folded into Ministry requests in R39): `followup roster-entered REQUEST_ID --set\|--clear` and `followup roster-bulk` ([#463](https://github.com/epiphany40223/parishkit/issues/463) PR 11b; see below), through the same `workflows.roster` service |
| `ministry_report` (roster rows) | Ministry requests' To enter by hand and Entered by hand Stages, which replaced Roster changes to enter (R39): `report roster`, counts, and its Entered by hand marks through `followup roster-bulk` ([#463](https://github.com/epiphany40223/parishkit/issues/463)); the rows through `export roster [--show S] [--ministry DUID] [--format F] [--timezone Z]` (PR 8g, [#463](https://github.com/epiphany40223/parishkit/issues/463)), written by `ministry_roster_views.export_body`, the retired page's writer |

The users commands (#952) call the same service functions as the
[Users page](../admin-portal/spec.md#portal-user-management), with its
checks, audit and alerts:

- `users list` prints each user's ID, email, Name, role, last successful
  sign-in and recorded identities, with the page's sort (`--sort`), and the
  applied configuration's `version`, which `users preview` takes; it is
  read-only and needs only a read-only session. Before the users upgrade, its `form` is
  `sign_in_rules` and its users are the exact-address rules that grant a
  role, each with its highest role and no Name; a domain rule's people are
  in the upgrade preview instead.
- `users preview-upgrade` prints the
  [users upgrade](../operations/spec.md#users-upgrade-from-sign-in-rules)
  preview: read-only, and unavailable (`not_available`) once the
  configuration holds users.
- `users preview --expected-version … --changes …` and
  `users confirm --token …` change users as `schedule preview` and
  `schedule confirm` change schedules: the change document names a saved user
  by `id` to change its Name or role or, with `delete`, to delete it; an entry
  with no `id` adds a user by `email`, `name` and `role` (Ministry leader by
  default); users it does not name stay unchanged. The document is
  `{"users": [...]}`. `users confirm` records `admin_cmd_users_confirm` and
  the page's `user_change_requested`, and a high-impact change also leaves
  the `policy_change` automation notice. The commands act as the
  Administrator who approved the session, so the page's
  [own-Administrator guard](../admin-portal/spec.md#user-change-checks-and-alerts)
  refuses an entry that demotes or deletes that Administrator's own user
  (`invalid`); another Administrator makes that change.
- `users import-leaders --preview` lists the ParishSoft Ministry leaders
  without a user, as the page's second table does (email, Name and Member
  DUID), and the import it would make; `--all` or repeated `--email` choose
  whom; with neither it only lists them. `users import-leaders --confirm
  --token …` applies that preview, and refuses (`invalid`) a token that is
  not an import review. Both run the page's import code, so existing users
  are skipped and nobody gets more than Ministry leader. The leaders are
  read under the command's own session, as the page reads them, so each
  listing is audited and a session the definer refuses is `session_ended`.
  The confirmation records `admin_cmd_users_import_leaders` and the page's
  import audit events. It sends nothing: the page's second step, the email
  review ([import, then email](../admin-portal/spec.md#import-then-email)),
  is `users email-leaders` with the imported addresses as `--email`, run
  once the import is applied.
- `users email-leaders --preview` is the
  [Email Ministry leaders](../admin-portal/spec.md#email-ministry-leaders)
  review: `--all` or repeated `--email` choose whom (one is required), and
  it prints each leader who would be emailed with the Ministries and open
  request counts the email states, who is skipped and why, the mode and,
  in Testing, the page's note that every email goes to the Testing
  recipient (whose address it does not print). `users email-leaders
  --confirm --token …` is its Apply. Both run the page's own functions
  (`leader_email_views.review_facts`, `review_plan`, `review_token` and
  `apply_review`), so the review is signed with the page's salt and binding
  and either channel applies the other's. The leaders' facts are read under
  the command's own session, through the same definer, so each review is
  audited by count and a session the definer refuses is `session_ended`.
  The request's database guard decides as for the page (the web login, a
  current Administrator, the reviewed configuration, campaign, mode and
  Testing recipient, at most 100 addresses, each a Ministry leader user
  leading one of the campaign's Ministries, mail not paused), and the
  reviewed facts must match those it records. A changed or expired review
  is `stale_version` (the guard's refusals included), paused mail
  `not_available` for both, a review with no current campaign with
  Ministries or an archived campaign `not_available`, and another
  Administrator's review `denied`. Neither is fresh-gated, as the page's
  review dialog asks for no recent sign-in. `--confirm` prompts, as every
  other command that sends mail does (`send confirm`, `delivery resend`,
  `test sample`): after the Administrator role is checked and before any
  transaction it shows how many leaders are emailed and the mode, never an
  address or name, and `--yes` answers it; `--preview` takes no `--yes`.
  The review token binds the Testing recipient by digest only, since a
  signed token is readable. The confirmation records
  `admin_cmd_users_email_leaders` with the page's
  `user_leader_emails_requested`, once: applying the same review again
  returns the first request. No document names a parishioner.
- `users timeline --user ID` prints one user's
  [Timeline](../admin-portal/spec.md#user-timeline): the summary (Name,
  role or when the user was removed, address, Ministries led, last sign-in
  and last email), the ParishSoft Families the address belongs to by DUID,
  campaign record ID and panel state (`shown`, `unavailable` or
  `not_in_campaign`, so a reader can tell why a Family has no lines) only
  (the page's Family names and codes are
  Family-level personal data, see
  [personal data](#personal-data-on-the-command-line); #1867), and every
  line, newest first, each with its instant, kind, what happened, detail,
  the DUID of the Family a Family line is about and, for an email, its
  delivery ID. `--kind`
  takes the page's Kind keys (`all`, `sessions`, `actions`, `views` for
  Pages viewed, `roles`, `emails`, `form`; `all` leaves page views out, as
  the page does) and `--from` and `--to` whole days in `--zone` (an IANA time
  zone, required with a day), as the page's From and Through do; the
  command prints every matching line, unpaged. An unknown user is
  `not_available` and a refused filter `invalid`. It is read-only, runs
  the page's own reads, and records the page's `user_timeline_viewed`
  with the user's record ID, plus the page's `family_timeline_viewed` for
  each Family whose lines it prints: it prints no Family summary, so a
  Family whose lines the filters all leave out was not looked at and is not
  recorded.

These need a full-scope session, except `users list`,
`users preview-upgrade` and `users timeline`; none is fresh-gated, as the page asks for no fresh
sign-in. The command shapes are defaults, pending Administrator confirmation.

`users list` and `users preview-upgrade` record the page's view event,
`portal_users_viewed`, with the number of users printed. They print Admin
portal users' own addresses and Names, which the page shows; they are not
Family data.

`events list` and `events acknowledge (--security EVENT_ID | --critical
TOKEN|-)` are the Admin home page's
[security events awaiting acknowledgement](../admin-portal/spec.md#user-change-checks-and-alerts)
and critical-problem banner. `events list` admits passively with
`CONFIGURE` (both are Administrators only), so any session scope reads,
records no event, as Home records none, and reads both in one snapshot
through the page's own pieces: `security_events.open_events` (the events
still on the session Administrator's dashboard, the actor named by account
ID rather than address) and the banner's `alert_counts`, `summary` and
`sign` over its 24-hour window, whose signed list of the counted rows (at
most 500) is printed as `critical.token`. `events acknowledge` needs a
full-scope session and admits as the page's post does, with the page's
capability (`MANAGE_USERS` for `--security`, `SYSTEM_LOGS` for
`--critical`); the pages' actions are not privileged and no confirmation, so
it is neither fresh-gated nor prompting, and creates no automation notice.
It runs the views' request-free `acknowledge_now`, which records the page's
`security_event_acknowledged` or `critical_events_acknowledged` and, through
a `record` callback in the same transaction and only when something was
acknowledged, `admin_cmd_events_acknowledge`. `--security` takes one event,
as the page's button does (unknown: `not_available`); `--critical` takes
`events list`'s token and acknowledges only the rows it lists that are still
inside the window and unacknowledged, so a CRITICAL row recorded after the
list stays (an altered token is `invalid`). A repeat acknowledges nothing
and records nothing. A restore under review is `unavailable`. The
[operator guide](../../../guides/stewardship-admin-automation.md#security-events-and-critical-problems)
lists the fields; the shapes are defaults pending Administrator
confirmation.

`followup list`, `followup show`, `followup update` and `followup bulk`
([#463](https://github.com/epiphany40223/parishkit/issues/463) PR 11a) are
the Ministry requests follow-up queue (the queue's table is the
`ministry_report` page's, which `followup list` covers with `report
ministry`), through the page's own pieces: its admission
(`ministry_followup_views._principal`), the shared report read (current
campaign, `admit_report_read`, the campaign read guard and the session
recheck), the queue's selection (`followup_page`, with its scope and
filters) and history (`followup_history`), and its services
(`workflows.followup.update_request` and `apply_bulk_outcome`).

- **Privacy.** Each row names a Member of a Family, so the documents print
  ids, versions, states, outcomes, the Ministry (DUID and name), the
  Member's standing in ParishSoft, the roster tick and instants, never the
  Member's name or DUID, the notes or a contact attempt's notes, and no
  command takes the queue's search. `--notes` and `--contact-notes` accept
  `-` to read standard input (one of them per run), so free text about a
  Member need not go into shell history.
- **Reads.** `followup list [--ministry DUID] [--action A] [--state S]
  [--outcome O] [--sort S] [--page N] [--size 25|50|100|250]` (50 rows by
  default) and `followup show REQUEST_ID [--page N]` admit passively, so
  any session scope reads, and record the page's
  `ministry_followup_viewed` (started, then succeeded or failed, naming
  the request's Ministry for `followup show`; `followup list`, which
  prints no email or phone, completes with the page's contact Ministries
  empty, [#2398](https://github.com/epiphany40223/parishkit/issues/2398)).
  A row's `ministry` and
  `ministry_name`, and the Ministry `followup show` records, are its
  Ministry in force, the one an Edit carried it into, which `--ministry`
  filters by
  ([#2331](https://github.com/epiphany40223/parishkit/issues/2331#issuecomment-6559704860));
  `family_ministry` is the Family's own Ministry, and `in_campaign` says
  whether that one is still in the campaign.
- **Save.** `followup update REQUEST_ID --expected-version N --state S
  [--outcome O] [--notes TEXT|-] [--contact-channel C --contact-at INSTANT
  [--contact-notes TEXT|-]]` is a request page's Save: the notes are kept
  when `--notes` is left out, as the page's form opens with them, and the
  contact attempt's instant is ISO 8601 with its offset, never a guessed
  zone.
- **Bulk outcome.** `followup bulk --outcome KIND:OUTCOME --request
  ID:VERSION ... [--contact-channel C --contact-at INSTANT
  [--contact-notes TEXT|-]] [--yes]` is the queue's bulk outcome with the
  dialog's optional contact attempt, all or none, for at most 250
  requests; it asks at the prompt (or takes `--yes`), as the page's
  confirmation dialog does, since a resolved request is closed.
- **Keys and audit.** Both changes need a full-scope session and run in
  the page's command scope. The request key binds each request's revision,
  as on the page: a bulk's per-request keys derive from it, so a repeat
  replays what was recorded and records nothing, while the same key with
  more requests resolves only the new ones. They record the services' own
  events (`ministry_request_updated`, and for a bulk
  `ministry_followup_bulk_applied`) and `admin_cmd_followup_update` or
  `admin_cmd_followup_bulk` in the same transaction, for each run that
  recorded something.
- **Refusals.** As the page's `_refused` does, the requests are checked
  before any field rule. A request that is not the current campaign's, or
  is outside the session's Ministries, is `not_available`, the same answer
  for both, so nothing says it exists. One changed or closed since its
  version, or whose Member ParishSoft no longer lists, is `stale_version`.
  Then the page's correctable refusals, and input past the page's lengths
  (5,000 characters of notes, 2,000 of contact notes, 250 requests; a bulk
  checks these before its prompt), are `invalid` with `error.fields`
  naming the option (`outcome`, `notes`, `contact_at`, `contact_notes` or
  `request`). An option that would have no effect is a usage error (exit
  2): `--outcome` without `--state resolved`, or `--contact-at` or
  `--contact-notes` without `--contact-channel`. Neither change is
  fresh-gated, as the page's action is not privileged.

The names, options and fields are defaults pending Administrator
confirmation; the
[operator guide](../../../guides/stewardship-admin-automation.md#ministry-follow-up)
lists the fields.

`followup export [--ministry DUID] [--action A] [--state S] [--outcome O]
[--sort S] [--format csv|xlsx|pdf] [--timezone Z]`
([#463](https://github.com/epiphany40223/parishkit/issues/463) PR 11c) is
the queue's Export these requests
([#1157](https://github.com/epiphany40223/parishkit/issues/1157)), streamed
as `export roster` is, with the same document (`campaign_id`, `file_name`,
`content_type`, `format`, `timezone`, `size`, `sha256`, `count`) on
standard error. The page renders the file on request and never stores it,
so, as for the other in-memory downloads, nothing is kept and there is no
history, Regenerate or download window
([#1398](https://github.com/epiphany40223/parishkit/issues/1398)). It
needs a full-scope session and is neither prompting nor fresh-gated, as
the page asks for no recent sign-in. It admits with the queue's own
`ministry_followup_views._principal`, passively first, so a reader without
the queue is refused before anything is read or built, then recording
activity as the download's post does, and reads through the shared report
read. The filters are `followup list`'s without the search (text naming
Members would stay in shell history) and without the page and size (the
file is the whole filtered set); `--state not_in_parishsoft` is not
offered, as the page's export refuses it
([#1217](https://github.com/epiphany40223/parishkit/issues/1217)).
`--format` defaults to xlsx and `--timezone` to UTC. The choices are
checked by the page's own `_choices` and the file is read and written by
the page's own `export_body` (the queue's whole selection, the Members'
contact details in the reader's scope, the page's document and writers),
so its files are the page's. A Ministry DUID or time zone the page refuses
is `invalid`, reported after the session recheck, with nothing recorded; a
PDF of more requests than the page allows (1,000) is `invalid` at `format`
with the page's words, recorded as the page records it (failed, with the
count reached). It records the page's `ministry_followup_exported` (the
count, the Ministry DUIDs in the file and whether the contacts were
operational), and no `admin_cmd_*` event. Nothing of the file is logged.
The name, its options and the document's fields are defaults pending
Administrator confirmation; the
[operator guide](../../../guides/stewardship-admin-automation.md#ministry-follow-up-download)
lists them.

`followup roster-entered`, `followup roster-bulk`, `followup
information-show` and `followup information-update`
([#463](https://github.com/epiphany40223/parishkit/issues/463) PR 11b) are
a resolved request's Entered in ParishSoft tick, the roster list's bulk
mark (Ministry requests' To enter by hand Stage since R39), and an Additional information item's page and Save, through the
pages' own pieces.

- **Roster tick.** `followup roster-entered REQUEST_ID --set|--clear
  --expected-version N` admits as the request page's tick does
  (`ministry_followup_views._principal`) and then refuses a Ministry
  leader at once (`denied`, as `workflows.roster.can_tick` does in the
  service), so a leader learns nothing of a request. `N` is the tick's
  current sequence, as `followup show` prints `roster.sequence` (0 before
  any tick); the command passes the page's next sequence to
  `set_roster_entered`, so a tick someone changed since is
  `stale_version`. A request that takes no tick (only a join or leave a
  person resolved as joined or leave confirmed does) is `invalid` at
  `request`; a tick that already says so `invalid` at `set` or `clear`.
  It asks nothing, as the page's tick does not. `--clear` is the request's
  Back to review of the mark
  ([undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage),
  [#1840](https://github.com/epiphany40223/parishkit/issues/1840)) and needs `--note TEXT|-`, as the page's dialog does; without one
  it is `invalid` at `note`. It records the undo through the page's
  service (`workflows.review.undo_entered`); `--set` takes no note
  (`invalid` at `note`), as the page's mark does not.
- **Bulk mark.** `followup roster-bulk --request ID:VERSION ... [--yes]`
  admits with the list's own `ministry_roster_views._principal`
  (Administrators and Staff) before any input or prompt, refuses more than
  250 requests or a request chosen twice before the prompt, and asks (or
  takes `--yes`), as the list's confirmation dialog does. It calls
  `mark_many_entered`, all or none; `VERSION` is each tick's current
  sequence.
  The operator finds the requests with `followup list --state resolved`
  (`roster.eligible`, `roster.entered`, `roster.sequence`). That list shows
  each Member and Ministry's newest request only, while Roster changes to
  enter reads every request, so an older resolved request that a newer one
  replaced can be missing from `followup list`: a known gap, handled on the
  page or by `followup roster-entered` with the ID.
- **Information item.** `followup information-show ITEM_ID [--page N]`
  admits passively with the page's `information_views._principal`
  (`ADDITIONAL_FOLLOWUP`, Staff and Administrators), reads through the
  shared report read and the page's `information_page` and
  `information_history`, and records the page's `information_viewed`
  (started, then succeeded or failed). It prints the item's id, version,
  disposition, instants, flags, replacement and completing account id,
  and each history revision's flags, account ids and instants: never the
  Family's name or DUID, its contact details (#1595), the submitted text
  or the Staff notes.
  `followup information-update ITEM_ID --expected-version N [--needed
  yes|no] [--completed yes|no] [--confirm-clear] [--notes TEXT|-]` is the
  item's Save through `responses.information.update_information`: a
  left-out option keeps its current value, as the page's form opens
  filled in (a repeat of a recorded key keeps its first revision's
  values), notes are at most 5,000 characters with line breaks as the
  browser counts them, and clearing a completed follow-up without
  `--confirm-clear`, the page's confirmation box, is `invalid` at
  `confirm_clear`. Its revision's review decision (#1685) follows the
  flags: needed or completed is Accepted; neither keeps a To review or
  Ignored item as it was; and clearing a To handle or Handled item sends it
  back to review, so the command never ignores an item on its own. Taking
  an Ignored item out of Ignored takes optional `--notes`, as the page's
  Back to review does
  ([#1889](https://github.com/epiphany40223/parishkit/issues/1889));
  clearing a completed follow-up, which undoes Handled, needs new `--notes`
  saying why (`invalid` at `notes` otherwise)
  ([undoing a terminal stage](../review-pipeline/spec.md#undoing-a-terminal-stage)).
- **Keys, scope and audit.** The three changes need a full-scope session,
  run in the page's command scope, and are not fresh-gated, as the pages'
  actions are not privileged. An item or request that is not a Live one of
  the current campaign is `not_available`. The key binds each entry or
  revision as on the page (the bulk mark's per-request keys derive from
  it), so a repeat returns what was recorded and records nothing, and the
  key with another change is `invalid`. They record the services' own
  events (`ministry_roster_entered` per entry, `information_updated`) and
  `admin_cmd_followup_roster_entered`, `admin_cmd_followup_roster_bulk` or
  `admin_cmd_followup_information_update` in the same transaction, once
  for each run that recorded something.

The names, options and fields are defaults pending Administrator
confirmation; the
[operator guide](../../../guides/stewardship-admin-automation.md#roster-tick-and-additional-information)
lists the fields.

`report roster [--show todo|all] [--ministry DUID]` is Roster changes to
enter through the page's own pieces: its admission
(`ministry_roster_views._principal`, Administrators and Staff, never a
Ministry leader), passive so any session scope reads, then the shared
report read (current campaign, `admit_report_read`, the campaign read
guard and the session recheck) and the page's `roster_rows` with the
page's Show and Ministry choices. A Ministry DUID outside the page's range
is `invalid`. Its rows name Members and Families, so it prints counts
only: the list's rows, joins, leaves, rows already marked Entered in
ParishSoft and rows a later response replaced, overall and per Ministry
(DUID and name). It records the page's `roster_changes_viewed` with the
page's context members and a `count` of 0, as the other report reads
count the rows they display. The
[operator guide](../../../guides/stewardship-admin-automation.md#reports)
lists the fields.

`export roster [--show todo|all] [--ministry DUID] [--format csv|xlsx|pdf]
[--timezone Z]` ([#463](https://github.com/epiphany40223/parishkit/issues/463),
PR 8g) is the list's in-memory download, streamed as `export limitations`
is, with the same document (`campaign_id`, `file_name`, `content_type`,
`format`, `timezone`, `size`, `sha256`, `count`) on standard error. It
needs a full-scope session and is neither prompting nor fresh-gated, as the
page's action is not privileged. It admits with the page's own
`ministry_roster_views._principal`, passively first, so a reader without
the page is refused before anything is read or built, then recording
activity as the download's post does, and reads through the shared report
read and `roster_rows` with `report roster`'s Show and Ministry choices.
`--format` and `--timezone` are checked by the page's own
`ministry_roster_views.export_choice` and written by the page's own
`ministry_roster_views.export_body` (the writer of the retired Roster changes
to enter page, folded into Ministry requests in R39), so its files are
the retired page's. A Ministry DUID, format or time zone the page
refuses is `invalid`, reported after the session recheck. It records the
page's `roster_changes_exported` with the rows in the file, and no
`admin_cmd_*` event; the row's Entered in ParishSoft tick is `followup
roster-entered`'s and `followup roster-bulk`'s (PR 11b). The name, its options and the
document's fields are defaults pending Administrator confirmation; the
[operator guide](../../../guides/stewardship-admin-automation.md#roster-changes-download)
lists them.

### Integrations and credentials

| URL names | Command or exemption |
| --- | --- |
| `integrations`, `integration_settings`, `integration_status` | `integration list`, `integration show TARGET` and `integration status TARGET [--watch S]` ([#463](https://github.com/epiphany40223/parishkit/issues/463)), the pages' reads (any session; no event, as the pages' reads record none; see below); `integration preview TARGET` and `integration confirm TARGET` for the settings page's non-secret Save and its Remove ([#463](https://github.com/epiphany40223/parishkit/issues/463); see below); `integration backup-probe [--folder LINK]` for the Off-site backups page's Test access ([#463](https://github.com/epiphany40223/parishkit/issues/463); see below); `integration preview parishsoft` takes the [refresh schedule](../background-processing/spec.md#refresh-schedule) with the page's validation, and `integration schedule-preview` prints the page's [seven-day preview](../admin-portal/spec.md#seven-day-preview) and [cost and freshness summary](../admin-portal/spec.md#cost-and-freshness-summary), for a saved or a proposed schedule ([#632](https://github.com/epiphany40223/parishkit/issues/632)) |
| `refresh_schedule_check` | `integration schedule-preview [--refresh-schedule DOCUMENT\|-]` ([#632](https://github.com/epiphany40223/parishkit/issues/632)): the ParishSoft page's no-save live check of the refresh schedule editor's rows, with the same validation, preview and cost summary (any session; no event, as the check records none; see below) |
| `dismiss_credential_result` | `integration dismiss TARGET --request-id ID` ([#463](https://github.com/epiphany40223/parishkit/issues/463); see below) |
| Key change status, the settings page's status line (`integration_status`; the separate `credential_status` page is retired, #1568) | `integration key status TARGET [--request-id ID] [--watch S]` ([#463](https://github.com/epiphany40223/parishkit/issues/463); see below) |
| Key replacement through `integration_settings` | `integration key replace TARGET` ([#463](https://github.com/epiphany40223/parishkit/issues/463); see [secret replacement](#secret-replacement) and below) |
| Finish switching through `integration_settings` (its review dialog; the separate `select_credential` page is retired, #1568) | `integration key finish-switching-preview TARGET` and `integration key finish-switching TARGET` ([#463](https://github.com/epiphany40223/parishkit/issues/463); see below) |
| Backup encryption key change, through `integration_settings` with proof of possession | `integration backup-key challenge`, `integration backup-key preview` and `integration backup-key confirm`; the page's I opened the newest backup with the kept private key is `integration backup-key confirm-opened` ([#2637](https://github.com/epiphany40223/parishkit/issues/2637)) ([#463](https://github.com/epiphany40223/parishkit/issues/463); see [secret replacement](#secret-replacement) and below) |

ParishSoft's organization is read-only for these commands
([#1554](https://github.com/epiphany40223/parishkit/issues/1554)):
`integration show parishsoft` prints `organization_id` and
`organization_name`, and a `--changes` document (for `integration preview`
or `integration key replace`) may carry `organization_id` back unchanged,
which changes nothing; another value is `invalid` at
`settings.organization_id`, in the words the page's Finish switching uses
("The ParishSoft organization is St. Example Parish (1234) and can't change
after setup."), as
[Parish and integration configuration](../admin-portal/spec.md#parish-and-integration-configuration)
describes.

The refresh schedule is given to `integration preview parishsoft` as
`--refresh-schedule DOCUMENT` (`-` reads standard input), with or without
`--changes` and never with `--remove`: a YAML or JSON document in the
stored `refresh_rules` shape, never the derived time lists. `rules` is
required (each `{"kind", "at"}` or `{"kind", "every", "from", "to"}`),
`skips` defaults to none, and `skip_around_family_emails` left out keeps
the schedule's current value as the page shows it (an explicit null is
refused). Times are wall-clock `HH:MM` in the zone the schedule runs in,
as on the page. Another member, a row of another shape, a `kind` other
than `full` (quick rules were removed in
[#1147](https://github.com/epiphany40223/parishkit/issues/1147)), a time
that is not exactly `HH:MM` or an `every` that is not one of the editor's
intervals is `invalid` at `refresh_schedule`, `refresh_schedule.rules[N]`
or `refresh_schedule.skips[N]` in fixed words, before the page's form could
quote it back, so no refusal echoes the input; any other target is
`invalid` at `refresh_schedule`. The mode posted is the one the page opens
in. The command posts
the document as the [schedule editor](../admin-portal/spec.md#schedule-editor)'s
own rows to the page's form, so the page's editor reads it: the same row
checks, kept off-quarter-hour times, validator, derived lists and mode, and
"an unchanged schedule keeps its stored keys exactly" (posted back
unchanged, in any row order, it is "No settings have changed."). A
refusal carries each problem with the page's words at its row. A new or
changed schedule has at most 64 rules and 16 skips, the editor's caps; one
past them is refused like any other malformed schedule, without echoing it
([#936](https://github.com/epiphany40223/parishkit/issues/936)).
Its preview adds `schedule` (null unless the schedule changes):
`timezone`, `before` (the schedule as the page showed it), `after` and
`differences`, the page review's list in words. `integration show
parishsoft` prints the schedule as the page shows it as
`refresh_schedule`, the document this option takes (an existing schedule
converted to rules, with any stored quick rows left out).
`integration schedule-preview` takes the same option for a proposed schedule,
or reads the applied one
without it, and its JSON document carries the page's seven days, cost and
freshness. Both follow the ParishSoft page's
[live checks and saving](../admin-portal/spec.md#live-checks-and-saving).

`integration schedule-preview` is the page's live check: the document is
parsed and refused exactly as for `integration preview` (another shape, or
a quick rule, is `invalid` without echoing it), posted as the
editor's rows and read by the page's editor, and previewed by the page's
own preview. As on the page, the editor's problems are answered, not
refused: `problems` lists each at its row with the page's words, `blocking`
says whether they would keep this schedule from being saved (only a
changed schedule's do) and `status` is the line beside Save. It also
prints `version`, `timezone`, `proposed`, `changed`, `schedule` (the
checked document, null while a row cannot be read) and `preview`: the
page's seven `days` (each with its `counts` and `times` in the page's
words) and its `line`, `summary`, `warning`, `freshness` and
`estimated_windows`, or null when there is nothing to preview. The grid's
quarter-hour cells, which draw the same days, are left out. Administrators
only (`CONFIGURE`), the role checked before standard input is read; then,
as `integration show`, admitted passively, read in one read snapshot,
rechecked and recording no event. ParishSoft not set up is
`not_available`.

`integration list` is the Integrations page: the applied configuration's
`version` and each integration's `target`, `name` (the page's label) and
`configured`. `integration show TARGET` is one settings page as it opens,
for `parishsoft`, `google_workspace`, `email`, `slack` or `backup` (the
Backup encryption key has its own proof-of-possession commands above):
`version`, `target`, `name`, `configured`, `removable` (the page's Remove),
`settings` (the stored public settings, `{}` for an optional integration not
set up), `key` (the latest key change line for a target with a key:
`state`, `at`, `message`, `request_id`; null when the page shows none),
`source` (ParishSoft only: `refresh status`'s refresh facts), and
`offsite_backup` and `probe` (Off-site backups only: the copy status, and
the session Administrator's latest Test access as the page shows it).
`integration status TARGET` is the status line the page follows, for the
targets with one (`parishsoft`, `google_workspace`, `slack`, `backup`):
`target`, `pending` and the same `key`, or `offsite_backup` and `probe`;
`--watch` stops once nothing is pending. All three are Administrators only
(`CONFIGURE`), admitted passively so any session scope reads, read through
the pages' own helpers and record no event, as the pages' GETs record none.
No key, key file or fingerprint is printed. The
[operator guide](../../../guides/stewardship-admin-automation.md#integrations)
lists the fields.

`integration preview TARGET --expected-version VERSION` is a settings
page's review, for the same five targets: with `--changes` (a JSON document
`{"settings": {...}}` shaped like `integration show`'s `settings`, any
non-empty subset of the page's fields, an omitted field keeping its applied
value, only `sender_name` nullable) the page's Save, or with `--remove` its
Remove (Slack and the off-site folder only; anything else, or one not set
up, is `not_available`, the page's 404). It needs a full-scope session, as
the page's posts record activity, passes the page's
[fresh gate](#fresh-gated-actions-from-the-command-line) with the live session, binds the
document to the page's own form in one read snapshot, and prints
`version`, `target`, `name`, `removing`, `changes` (each `field` with its
stored `before` and `after`) and `preview.token`, the page's own signed
binding (salt per integration). It records nothing. The page's refusals
are `invalid` at `settings.<name>` or `settings` (no change); Slack not yet
set up is `invalid` at `key`, as its key sets it up; keys and stored
refresh schedule keys are never accepted in `--changes` (the schedule is
changed only through `--refresh-schedule`, above), and an unchanged
ParishSoft schedule keeps its stored keys exactly. `integration confirm TARGET --token TOKEN`
is the page's Apply, through `admin_editing.confirm_intent` with the
page's salt and fresh gate: it is fresh-gated and prompts, naming the
integration and the settings the review changes, never their values. It
checks the Administrator capability (renewing nothing) before it reads the
token, the stored settings or anything else, so a full-scope session whose
user is no longer an Administrator is `denied`, never `invalid` or
`not_available`, and sees no prompt
([#1339](https://github.com/epiphany40223/parishkit/issues/1339)). In the
request's transaction it records `admin_cmd_integration_confirm` with the
fresh gate's event and `fresh_gated` notice, and, for Slack, a
`policy_change` notice and the `automation_policy_change` incident (see
[notifications](#notifications)). A repeat returns the original request and
records nothing new, the fresh gate's trail included.

`integration backup-probe [--folder LINK]` is the Off-site backups page's
**Test access** and `integration dismiss TARGET --request-id ID` a key
change line's **Dismiss** (`parishsoft`, `google_workspace` or `slack`;
`ID` is `integration show`'s `key.request_id`). Both need a full-scope
session, as the pages' posts record activity, and an Administrator; neither
page action is privileged or asks for a confirmation, so neither command is
fresh-gated or prompts. `integration backup-probe` queues the page's own
check (`integration_views.queue_probe`) of the given link, or of the saved
folder without `--folder`, as the Google Workspace mailbox user; the command
never contacts Google, as the Workspace installer answers the check. In the
check's transaction it records `admin_cmd_integration_backup_probe` and
prints `pending` and `probe`, as `integration show backup` prints it; a
watch of `integration status backup` follows it. The local environment is
`invalid`; Google Workspace mail not set up is `invalid` at
`google_workspace`, and no folder (none given and none saved) or a link
that is not a Drive folder at `folder`, with the page's words; another
Administrator's Workspace change in between is `stale_version`.
`integration dismiss` calls the page's own `dismiss`: only the line the
page shows now, and only a finished one (`updated` or `failed`), is
dismissed, recording the page's `credential_result_dismissed` with
`admin_cmd_integration_dismiss` in one transaction. Any other request is
the page's silent no-op: `dismissed` false, exit 0, nothing recorded. A
required integration not set up is `not_available`. It prints `target`,
`request_id` and `dismissed`.

`integration key status TARGET [--request-id ID] [--watch S]`
(`parishsoft`, `google_workspace` or `slack`) is the key change's status,
which the settings page's status line shows (until #1568 it was the **Key
replacement status** page): any session of an Administrator reads it, and it records
nothing, as the page's read records nothing. As on the page, only the
session Administrator's own key changes are read (`secret_request_status`),
by default the latest for `TARGET`; another Administrator's, another
integration's or an unknown one is `not_available`. It prints `target`,
`request_id`, `state` (the page's technical state), `pending` and
`selectable` (the page's Finish switching button, `_selectable`); a watch
stops once nothing is pending. Without `--request-id`, a watch keeps
following the key change its first read found. As on the page, a change is
no longer pending once the key is installed and acknowledged, even while
its automatic switch is still queued; `integration status TARGET` shows
whether that switch finished. `integration key finish-switching-preview
TARGET` is the review that **Finish switching to the new key** opens in
the settings page's review dialog: it needs a
full-scope session, as the page records activity, passes the page's
fresh gate with it (a preview records no notice), and is offered only
while the settings page's key change line is `unselected`; otherwise it is
`not_available`. It runs the page's own `_selection`, candidate check and
salt (bound to the key change), so a token from either channel confirms on
the other: a key no longer current is `stale_version`, and a switch that
would change the loaded ParishSoft organization is `invalid` at
`organization_id` with the page's words. It prints `version`, `target`,
`name`, `request_id`, `changes` (`field`, `before`, `after`: the settings
saved with the key, as the page's table) and `preview.token`. No output
field prints a fingerprint, but `preview.token` is the page's own signed,
not encrypted, binding of the reviewed patch, which selects the new key by
its fingerprint, exactly as the page's hidden form field does; the guide
passes it back on standard input (`--token -`) so it stays out of
argument lists and shell history. `integration key finish-switching TARGET --token
TOKEN` is the page's confirm button, through `admin_editing.confirm_intent`
with the page's salt for `TARGET`'s latest key change, the page's
frozen-base request schema, `_selection` as the current scope and the fresh
gate: it is fresh-gated and prompts, naming the integration and the
settings it also changes, never their values. As for `integration
confirm`, the Administrator check comes before any lookup or prompt, so
Staff is `denied` whatever the token or target. A token for an earlier key
change, or another page's, is `invalid`; so a repeat of an applied token
after a newer key change started is `invalid` too, not the original
request. A switch that would change the loaded ParishSoft organization,
found again under the lock, is `invalid` at `organization_id`, where the
page answers its refusal page with status 503. In the request's transaction it
records `admin_cmd_integration_key_finish_switching` with the fresh gate's
event and `fresh_gated` notice and, as it selects a new integration key, a
`policy_change` notice and the `automation_policy_change` incident (see
[notifications](#notifications)). A repeat returns the original request and
records nothing new.

`integration key replace TARGET --expected-version V (--secret-file PATH |
--secret-stdin) [--changes JSON] [--yes]` (`parishsoft`, `google_workspace`
or `slack`) is a settings page's **Save** with a new key pasted, through the
page's own pieces: the key arrives from the host wrapper on the line after
the preamble (see [secret replacement](#secret-replacement)). It is full
scope, fresh-gated and prompting. The Administrator check comes first, so
Staff is `denied` before the key is read. Then, admitting as the page's
post does and passing its sign-in instant with the live session (unrecorded:
nothing is done yet), it binds `--changes` (the `integration preview`
document, `{"settings": {...}}`, as literal JSON: standard input carries
the key; omitted settings keep their applied value; no refresh schedule,
which the page refuses with a key) to the page's `IntegrationForm`, and the
key to its `InlineCredentialForm`, in one read snapshot. Another version is
`stale_version`; a key change for `TARGET` still being checked or installed
is `not_available` (the page hides its key field then); installer
discovery not yet published is `unavailable`; each refused setting is
`invalid` at `settings.<name>` and a refused key at `key`, in the page's
words, never quoting it. Slack not yet set up is set up by its key, with
`channel_id` in `--changes`. The prompt names the integration, says
whether this sets it up or replaces its key, names the settings saved with
it (never their values) and says the current key stays in use if the
installer's check fails; `--yes` answers it. It then binds the forms again,
verifies the signed intent as the page does (`integration_views.key_intent`)
and stages through the page's `stage_key` and `save_credential`: sealed for
the target installer's published handoff, staged under the SQL intake
guard (`admit_admin_action` for `SECRET_REPLACEMENT`, which records the
fresh gate's event and `fresh_gated` notice), then the selection request,
whose durable transaction also records
`admin_cmd_integration_key_replace` (subject: the automation session) and,
as it selects a new integration key, a `policy_change` notice observing
`automation_policy_change`. If the selection cannot be recorded, the staged
key is cancelled, as on the page. Nothing is written directly: the
target's installer checks the key with the provider and installs it, the
consumer acknowledges it and the configuration installer switches to it,
as for the page. It prints `version`, `target`, `name`, `setup`,
`changes` (`field`, `before`, `after`: public settings only),
`key_request_id` (which `integration key status --request-id ID --watch S`
follows) and `request` (the selection, as `config request show`); never
the key or its fingerprint. Each run is a new key change, with no
`--request-key`: a repeat while the first is pending is `not_available`,
and a later error is `outcome_unknown` naming the selection request.

The Backup encryption key page's three key-change steps, and its
confirmation that the newest backup opens, run through the page's own
pieces in `accounts.backup_key` (full scope, as the page's posts record
activity; Administrators only, the role checked before the value's line is
read, so Staff is `denied` before anything else; a read-only session is
refused; the page has no step-up any more, #1547):

- `integration backup-key challenge --public-key-file PATH` runs the page's
  `check_new_key` and `start_proof` in one read snapshot. `PATH` is the
  PEM public key `openssl` wrote (`stewardship-backup.pub`), read as
  the page reads a paste. Every refusal in the operations
  specification's
  [admitted public keys](../operations/spec.md#admitted-public-keys) list,
  in its order, is `invalid` at `public_key` in that list's words, with
  its error code, never quoting the file. It prints `version`, `current` (the
  page's "Key in use": `source`, `fingerprint`, `backup_at`),
  `fingerprint` (the new key's), `challenge` (the page's one base64 line,
  an ML-KEM-1024 encapsulation to the new key), `commands` (the page's
  four fixed proof commands, exactly as the operations specification's
  [proof](../operations/spec.md#proving-the-private-key) gives them:
  `macos` and `macos_file`, the Mac forms with Homebrew's `openssl` named
  as `"$(brew --prefix openssl)/bin/openssl"`, from the clipboard and from
  the file;
  `git_bash`, from Git Bash's clipboard; and `file`, from the file with
  `openssl`, for Linux and Git Bash. The challenge is never inside a
  command, and the file forms read it saved as `challenge.txt` in the key
  folder, for example with `jq -r .challenge`) and
  `intent`, the page's own signed intent, in which the pasted key is
  encrypted under a server key exactly as in the page's hidden field
  (valid fifteen minutes). It records nothing.
- `integration backup-key preview --intent TOKEN (--code-file PATH |
  --code-stdin)` runs the page's `finish_proof`: a code the page refuses
  (`code_format`, `code_openssl_failed`, `code_mismatch`) is `invalid` at
  `code` in the page's words, with its code (the same intent may be tried
  again); an expired intent, or one made before the settings
  changed, is `stale_version`; an altered one is `invalid` at `intent`;
  another Administrator's is `denied`. A match is reviewed by the page's
  `review_change` (which the page's review also calls): it prints
  `version`, `changes` (one row, `field` `fingerprint`, `before` (null
  where the page says "Not known yet") and `after`) and `preview.token`.
  It records nothing.
- `integration backup-key confirm --token TOKEN|-` (fresh-gated and
  prompting) refuses a token the page did not sign before the prompt. The
  prompt names the old and new fingerprints, as the review shows them,
  says every Administrator is told and that backups already made stay
  sealed to the old key; `--yes` answers it (`--token -` needs it). It
  then confirms through `admin_editing.confirm_intent` with the page's
  salt, with the fresh gate under the work lock (its event and
  `fresh_gated` notice), and in the request's durable transaction records
  `admin_cmd_integration_backup_key_confirm` (subject: the automation
  session) and a `policy_change` notice observing
  `automation_policy_change`. The configuration installer applies it and
  its activation records the `backup_key_replaced` security event, as for
  the page. It prints `created` and `request`; a repeat returns the
  original request and records nothing new, and a later error is
  `outcome_unknown` naming the request.
- `integration backup-key confirm-opened --fingerprint FP` is the page's
  **I opened the newest backup with the kept private key** (#2637): full
  scope, and not fresh-gated, as the page's action is not privileged; the
  page asks no confirmation, so it does not prompt. While a key change still
  waits for its proof and the newest backup is sealed to `FP` (16
  lowercase hex characters), it records, through the page's own
  `backup_key.confirm_opened`, the page's `backup_key_opened` (subject: that
  backup) and `admin_cmd_integration_backup_key_confirm_opened` (subject:
  the automation session) in one transaction. It prints `fingerprint`,
  `backup` and `recorded`; `recorded` false (and `backup` null) means no
  key change waits for its proof or the newest backup is sealed to another
  key, and nothing was recorded. A confirmation covers every key change up
  to that backup, whatever its key, so a repeat records nothing.

No private key, typed code or pasted text appears in any output, log or
audit row; the fingerprints are printed only where the page shows them.

Secret values never pass through command output. The backup destination is an
`integration` target; backups themselves already run as `pk-stewardship
backup`, and backup status is part of `status`.

### Setup wizard

`setup`, `setup_finishing`, `setup_source`,
`setup_branding`, `setup_branding_asset`, `setup_credential`,
`setup_confirmation`, `setup_mail`, `setup_mail_status`,
`setup_notification`, `setup_notification_status` and `setup_step` are
permanent exemptions. The
first-Admin wizard is a one-time, browser-led flow that stages credentials and
uploads, with `pk-stewardship bootstrap` as its offline counterpart. See
[bootstrap and first-Admin wizard](../admin-portal/spec.md#bootstrap-and-first-admin-wizard).

### Excluded actions

- **Campaign purge** stays a guarded Admin web workflow with no console
  equivalent, as the
  [architecture](../architecture/spec.md#public-interfaces) requires.
- **Restore release, reopen, archive and return to Testing** have no pages
  yet. When they land, they follow the
  [rules for new Admin actions](#rules-for-new-admin-actions); whether their
  final confirmations may run from the command line is decided in each
  workflow's own specification.
- **Update ParishSoft** (ADM-09)'s final confirmation runs from the
  command line, fresh-gated and prompting, as
  [Update ParishSoft commands](#update-parishsoft-commands) says
  ([#1755](https://github.com/epiphany40223/parishkit/issues/1755)).

## Existing operator commands

These stay as they are and are not wrapped by `pk-stewardship admin`. They act
as the host operator (`actor_kind` `operator`), not as a portal user:

- diagnostics: `health`, `load-check`, `source-form-check`, `healthcheck`,
  `installer-healthcheck`, `upgrade-check`, and the database connection
  source checks `database-sources` and `hba-check` (see
  [database connection sources](../operations/spec.md#database-connection-sources));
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
- restore: `restore-check`, `restore-compare` and `restore-begin` (see
  [restore](../operations/spec.md#restore));
- automation: `revoke-automation-sessions` (see [session rules](#session-rules)),
  run in every restore and available to end every session at once;
- backup: `backup` (including the request mode that
  [System health](../admin-portal/spec.md#take-a-backup-now) adds),
  `backup-open` and `backup-key-check` (the key pair is made and proved
  with `openssl`, not the image; `backup-keygen` and `backup-prove` are
  removed, see the operations specification's
  [Backup encryption key](../operations/spec.md#backup-encryption-key));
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
portal user.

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
([#817](https://github.com/epiphany40223/parishkit/issues/817); see
[Testing sends](#testing-sends)), widened to every file format by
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
  only for a terminal or a `-` input; export fetch with digest check, no
  overwrite and refusal to stream to a terminal;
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
- **confirmation:** each prompting command changes nothing on a wrong answer
  or end of input (exit 4), acts on the correct typed value, and acts with
  `--yes`; a prompting command with a `-` input and no `--yes` is refused;
  the structured log records `prompt` or `yes`;
- **secret replacement:** the wrapper refuses a secret argument, a file with
  group or other permissions or another owner (checked on the open
  descriptor, so a file swapped after opening is not read), piped
  `--secret-stdin` without `--yes`, and an oversize value, and the command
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
- **seam:** `AdminCaller.from_automation` is referenced only from
  `admin_cli`; every module moved onto the seam keeps its existing view
  tests, changed only in call signatures; a read-only automation caller is
  refused by `authenticated_admin(activity=True)`, `admit_admin_action` and
  `sign_in_instant` directly, without the dispatcher;
- **parity:** for every command, the same capability denial, stale refusal
  and success as the page through the shared function, with the same domain
  audit events plus one `admin_cmd_*` event for state changes whose subject is
  the automation session; `--expected-version` refusals; the route-parity
  test and the command catalog are complete;
- **audit registration:** every new event type has its `Action` or
  `DIRECT_AUDIT_TYPES` entry and a description sentence;
- **previews:** a token confirms once; an expired, altered, other-user or
  stale-inventory token is refused with nothing changed; a repeated confirm
  returns the original record;
- **scopes:** read-only sessions are refused every state-changing, fresh-gated
  and export command, in Python and, for the six changed guards and each
  ADM-13 action guard, in SQL;
- **output:** golden documents for each read model's `to_document()`; a
  field allowlist test proving no personal-data field appears; the page and
  the command read through the same function; the exception-to-exit mapping in its stated
  order; a generated request key is on standard error before the action;
- **exports:** the streamed bytes match the stored export's size and digest;
  audit parity with the page download;
- **migrations:** the frozen-file digest pins, the function-equality check and
  upgrade parity from the previous release tag.

PostgreSQL-backed tests use the existing disposable database fixtures. Before
the first Production use, a documented human run in the
[local environment](../local-environment/spec.md) exercises pairing, a
container restart with the session kept, a schedule change, a refresh, a
chosen-Family test, a pause and resume with and without `--yes`, an export
fetch, revocation from the portal, and the notices.

## Delivery plan

Each PR has its own independent review and full CI. The order puts what the
live campaign needs first: reading state, moving schedules, refreshing,
testing and controlling sends. The go-live steps matter again only for the
next campaign and come last. PR 1 to PR 3 go in order; later PRs depend on
PR 3 and may land in any order, except that PR 6, PR 7, PR 10 and PR 12
follow PR 5, which makes fresh-gated actions accept automation. The PR
entries keep the names of their time: `require_fresh` became
`sign_in_instant` when #1547 removed the sign-in age checks. PR 2 and PR 5
carry the schema changes, and PR 10 handles secrets; all three get
security-focused reviews, and none is deployed to Production without the
Administrator's approval of that deploy.

On `main`, PR 0 to PR 7, PR 8a to PR 8f, PR 9 and PR 12 have landed;
PR 8g, PR 10 and PR 11 have not, so their commands are pending exemptions in
the [action inventory](#action-inventory), and the
[ADM-11 checklist](../../../tasks/stewardship/admin-portal.md#adm-11-admin-automation-interface)
records each landed part's evidence. `pk-stewardship admin commands` lists
exactly the commands that exist.

- **PR 0:** this specification, the ADM-11 package and its checklist.
- **PR 1, seam only:** `AdminCaller` with its web constructor, and the PR 1
  extractions; no behavior change.
- **PR 2, automation sessions:** the first migration; the automation
  constructor and command sessions, with `require_fresh` refusing automation;
  pairing, the host wrapper and its tests, and the session file; the approval
  page and the Automation access page with every live session; notices,
  their dashboard display and acknowledgement, and the four incident kinds; the
  maintenance task; `revoke-automation-sessions` and its steps in the restore
  procedure and backup runbook; `login start`, `login wait`, `logout`,
  `whoami`, `sessions` and `commands`; both refusals; lifecycle rules and
  audit events; and the operator guide.
- **PR 3, read-only status,** in two parts. **PR 3a:** read models and
  `to_document()`, `status`, `send progress`, `send history`,
  `schedule show`, `task list`, `task show`, `--watch`, and the route-parity
  test with its exemption list. **PR 3b:** `go-live readiness` and
  `go-live progress`, which matter again only for the next campaign. Later
  PRs depend on PR 3a.
- **PR 4, schedules:** `schedule preview`, `schedule confirm` and
  configuration request status.
- **PR 5, fresh-gate acceptance,** in two parts. **PR 5a:** the second
  migration; the automation branch of `require_fresh` (including the secret
  replacement call sites) and the post-cleanup check. **PR 5b:** the
  confirmation prompt and `--yes`; the fresh-gated notices.
- **PR 6, refresh and Testing sends,** in three parts. **PR 6a:**
  `refresh start` and `refresh status`. **PR 6b:** `test sample-preview` and
  `test sample`, at the prompt. **PR 6c:** `test families-preview`,
  `test families` and `test status`, after PR 5; the preview's `--names`
  export followed PR 8b (#817).
- **PR 7, delivery controls,** in two parts. **PR 7a:** Family portal
  maintenance (`portal maintenance show` and `portal maintenance set`).
  **PR 7b:** pause, resume and closed-campaign resolution (`send controls`,
  the page's read, first).
- **PR 8, reports and exports,** in five parts. **PR 8a:** the log commands.
  **PR 8b:** the export lifecycle with streamed fetch (including the
  wrapper's `export fetch` and its tests). **PR 8c:** the aggregate report
  reads, and later `report source-form`. **PR 8d:** digests (`digest daily`, `digest weekly`,
  `digest weekly-request`, and later `digest list`; replaced by
  `report-email` in #1786). **PR 8e:** the Family-level exports that
  create an export record without the Family keys (`export financial`,
  `export information`, `export ministry`, and `export ministry-packet`,
  removed with the Follow-up packet by
  [#2394](https://github.com/epiphany40223/parishkit/issues/2394)).
  **PR 8f:** the Campaign Family directory's exports (`export
  directory`, `export postal`). **PR 8g:** the one-Family timeline
  export (`export
  family-timeline`, with the page's export form and migration 0063), and
  the Roster changes to enter download (`export roster`).
  **PR 8h:** the exact daily exports (`export exact …`), the Census changes
  download (`export census`), then the in-memory Limitations download
  (`export limitations`) after issue #752 (the response lists were
  removed, #933).
- **PR 9, operations,** in three parts. **PR 9a:** task retries. **PR 9b:**
  delivery reads and resolution. **PR 9c:** `resend` and refusal clearing, at
  the prompt.
- **PR 10, other configuration:** campaign, content (`content list`,
  `content show` and `content history` first, then `content preview` and
  `content confirm` for the Delete and the plain-text preview, then their
  `--edit` mode for the editor's Review and Apply, #1873), Ministries, parish, logos
  and Share options
  (`parish show`, `ministries list`, `branding show` and `campaign shares`
  first, then `parish preview` and `parish confirm`, and `campaign
  shares-preview` and `campaign shares-confirm`), hosted files (`files list`,
  `files delete`, `files rename`), artwork (`artwork show`, then
  `artwork remove-preview` and `artwork remove`), the No-reminders
  WorkGroup (`workgroup show`, `workgroup preview`, `workgroup confirm`),
  Campaign settings (`campaign show`, `campaign preview`, `campaign
  confirm`),
  branding confirmation, integration settings
  (`integration list`, `integration show` and `integration status`, then
  `integration preview` and `integration confirm`) with the
  backup folder probe, and secret replacement: integration key replacement
  (`integration key replace`),
  finish switching and the backup key change, with the wrapper's secret
  input.
- **PR 11, users and follow-up:** users (including the
  [high-impact changes](#high-impact-changes)), event acknowledgements and
  follow-up updates. #922 retired the assignment and Chairperson commands,
  and #952 replaced the rule commands with the
  [users commands](#users-and-follow-up), which its slices land with their
  routes, ahead of the rest of PR 11; the event acknowledgements
  (`events list`, `events acknowledge`) land ahead of it too.
- **PR 12, go-live and Cancel go-live:** the
  [Go live page's actions](#production-transition-and-withdrawal): the
  verified readiness preview and Start go-live, the Prepare step's status,
  retry, refresh-again and stop, Confirm Production, the Production
  preparation retry and Cancel go-live
  ([#1809](https://github.com/epiphany40223/parishkit/issues/1809)), and
  the Testing responses list as a streamed file.

## Decisions

Decided by the Administrator on October 4, 2026, on #463: what was proposed,
what was decided, and why. Items 12 to 15 were decided later that day, on the
Administrator's reasoning that the command line runs only on the deployment
host, so anyone able to use it has already wholly compromised the system, and
items 16 to 19 last, closing every open question.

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

## Non-goals and rejected alternatives

- **Browser automation of the UI:** fragile against label changes (see #462)
  and unable to carry a Google sign-in.
- **Direct SQL writes:** bypass application validation and the audit trail.
- **A request-faking adapter** that builds a fake `HttpRequest` with CSRF
  marked as done, so commands call views unchanged: a back door shaped like
  the front door. `AdminCaller` makes the channel explicit instead.
- **A CLI that calls the web over loopback HTTP:** needs cookie and CSRF
  handling, per-view JSON rendering, and host and origin checks for an
  internal caller, for no gain in parity over the shared service layer.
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
