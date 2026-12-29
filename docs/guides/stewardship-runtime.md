# Stewardship runtime operator guide

This guide covers the [Phase 1C runtime foundation](stewardship-phase-1c.md),
following the [operations specification](../specs/stewardship/operations/spec.md).
It is not production deployment or release approval. Until the Phase 1C review
gate and later product owners finish their work, use disposable/local deployments.
The [deployment settings reference](../development/stewardship-deployment.md)
describes common path precedence and non-secret configuration inputs.

## Storage and identities

Application and infrastructure containers use filesystem UID/GID `10001:10001`.
Only exact mounts determine their file authority; PostgreSQL logins are separate
for each role and credential target. Directories are `0700`, private files `0600`.
Online containers never repair ownership or permissions. Do not recursively
chown an existing deployment to overcome startup refusal.

Operational Compose uses its private PostgreSQL service, with no published SQL
port and explicit non-TLS transport on that isolated bridge. Runtime/provisioning
reject remote SQL hosts instead of negotiating libpq's unverified TLS fallback.
Literal loopback is admitted for isolated operator/test connections; the Compose
renderer still requires `postgres:5432`. External SQL needs a separately designed
verified-TLS profile and is not supported by this runtime.

Linux production uses rooted bind mounts by default. Prepare an empty runtime
root owned by the deployment UID/GID, and run the provisioning command as that
owner. A host operator may create/chown that explicitly selected **new empty**
directory before running the non-root helper; no existing application data is
adopted. Override independent stores and credential paths in the input YAML.
All destinations must be empty and owner-only at initial provisioning.
An overridden credential file must have a dedicated private parent containing
only that target's credential and recognized private protocol files. A shared
directory is not an acceptable installer write mount, even outside the runtime
root. The generated Valkey ACL directory is reserved independently of the broker
password-file override.

Docker Desktop file shares may report unexpected ownership despite host chmod
or chown. Use a newly created native Docker volume instead. The operator initializes
ownership of that empty volume for UID/GID `10001:10001`; only this provisioning
helper sees the broad new storage root. Application services subsequently receive
individual file/directory bind mounts, never the volume root. Determine the
volume's actual daemon-side `Mountpoint` using `docker volume inspect`, and pass
its runtime-root subdirectory as `--bind-source-root`. This rewrites Compose bind
**sources** below the configured runtime root, leaving container targets and
configuration references unchanged. External overrides remain explicit host paths
and need independently provisioned mounts; the option does not map arbitrary
outside paths into the volume. Do not guess a Docker Desktop host-side path.

The native-volume fixture in
[`test_runtime_provisioning_container.py`](../../tests/stewardship/test_runtime_provisioning_container.py)
demonstrates UID ownership, network-disabled provisioning, source mapping and
private static-file collection. Its fixture-only root helper is not an application
service and is restricted to its newly created UUID-named volume.

## Initial preparation

Prepare a non-secret deployment YAML outside the new runtime root. Set an absolute
runtime root, profile and public origin. Production requires a standard HTTPS DNS
origin and the immutable approved GHCR application digest; development uses
`parishkit-stewardship:development`. The operational supervisor/rotation contract
currently supports one web container with multiple Gunicorn workers. All process,
thread, connection, download and overlap budgets still undergo validation.

Run in the application image as UID/GID `10001:10001`, with no network, read-only
root, dropped capabilities and no-new-privileges, mounting only the new destination
storage read-write and the input YAML read-only:

```text
pk-stewardship provision-runtime --config /run/operator.yaml --image IMAGE
```

For native volumes add `--bind-source-root DAEMON_RUNTIME_ROOT`. For development
reload add `--checkout ABSOLUTE_HOST_CHECKOUT`; the generated consumer source mount
is read-only and only its `src` subtree is exposed. Do not put secrets in source.

This creates independent SQL and web/worker/scheduler/mail-dispatch Valkey passwords, the restricted server ACL,
the stable startup inode, exact per-service YAML, and three complete Compose files
under `config/services/`: `compose.json`, which every command uses,
`compose-initial.json` and `compose-slack.json`. The last two are for
deployments that already use them; the deployment runbook says
[how they differ](stewardship-deployment-runbook.md#commands-and-generated-paths).
It creates empty provider/key/handoff/storage directories, but does not connect
to a database, initialize an application, start services, or generate provider
credentials. The private provisioning intent/completion markers are not ordinary
application config and must not be edited to bypass refusal.
Preparation creates the broker identities used by the worker, scheduler and
mail-dispatch services started in step 7; preparation itself does not start
those services or grant domain operations. Per-identity Valkey overrides follow the
[deployment reference](../development/stewardship-deployment.md).

An interrupted preparation resumes with the **same** input configuration, image,
checkout and source mapping. Existing generated passwords are retained; conflicting
artifacts cause refusal. A completed preparation refuses repetition. Never delete
its markers to turn a populated deployment into a fresh installation.
Each retry rechecks the closed planned storage inventory. An empty/partial first
intent can resume only before any other artifact exists; mismatched or unexpected
state is preserved and refused, not repaired or deleted.
Private temporary files left by an interrupted atomic write are tolerated only
when their names match an exact planned target and their owner, mode, file type
and link count satisfy admission. They are preserved, never used as replacement
credentials or automatically deleted; unrelated residue still causes refusal.

Collect packaged public assets with a separate fresh non-HTTP process, mounting
only the empty static destination read-write:

```text
pk-stewardship collect-static --destination RUNTIME_ROOT/cache/static
```

The collector uses a dummy database and ephemeral process signing value. No
deployment/provider credential is required. It refuses nonempty targets and never
clears a directory. Inspect a partial failed output, preserve it under a separate
operator-selected name and recreate an empty destination at the configured path
before retrying; do not mix user uploads or authenticated exports into public static
storage. Caddy mounts the completed static tree read-only. Because the
collector never overwrites a tree, every upgrade refreshes it into a new
empty `cache/static` with the image being started, and a rollback or a
restore either puts back the tree an upgrade kept for that release or
refreshes it the same way,
as the [deployment runbook](stewardship-deployment-runbook.md#upgrade)
describes.

Supply the Google OAuth client document in its exact owner-only credential file:
JSON with only `client_id` and `client_secret`. Configure authorized Google redirect
URIs for the selected origin. Do not use Google Workspace mail credentials here.
No other provider credential is needed for this pre-wizard foundation.

## First database and application startup

Use `compose.json` and a stable explicit project name for **every**
command. The following arguments follow that common `docker compose` prefix;
replace the placeholders with the exact generated profile configuration paths.
Generate and retain one deployment UUID and select the initial Admin Google email.

1. `up --detach --wait postgres valkey` starts only persistent dependencies.
2. `run --rm database-provision database-roles --config PROVISION_CONFIG --confirm-deployment UUID`
   binds the empty database and new restricted SQL identities to this deployment.
3. `run --rm bootstrap bootstrap --config BOOTSTRAP_CONFIG --phase prepare --deployment-id UUID --admin-email EMAIL`
   prepares minimal Testing authority, independent application keyrings and
   per-target private handoff keys. No online service may run yet.
4. `run --rm migration` applies the current schema once with the separate schema
   owner and establishes the configured initial download limit through its guard.
5. `run --rm database-provision database-grants --config PROVISION_CONFIG --confirm-deployment UUID`
   installs the closed runtime grants. It never grants future tables automatically.
   Unexpected existing broader grants cause refusal, not automatic revocation.
6. Repeat the bootstrap command with `--phase import` and the same UUID/email.
   Only exact empty/matching database/YAML/key state can be materialized.
   Purpose-bound key inventories are installed before private journal retirement,
   so online key admission does not require a later rotation to become usable.
7. Start `web`, `worker`, `scheduler`, `mail-dispatch`, `config-installer` and the
   ParishSoft, Google Workspace and Slack credential installers
   ([the others are not started](stewardship-credential-installers.md#which-installers-run)). The worker and mail-dispatch mount the still-empty
   ParishSoft, Workspace and optional Slack credential directories and start
   without those files; isolated setup checks use their sealed handoffs. After readiness and authorized ingress prerequisites,
   start `caddy` for production.

Initial bootstrap is not the product setup wizard. The initialized minimal Testing
authority lets the initial Google Admin reach the pre-wizard state; the completed
parish/campaign setup UX is Phase 2. Existing application data without a matching
initialized authority is not imported or silently adopted.

On the original Admin login's **Finish setup** step, tick the confirmation and
select **Check readiness and finish setup**. Its progress page, Finishing
setup, shows each step and how many services have acknowledged each key.

No server step follows
([setup credential pickup](../specs/stewardship/operations/spec.md#setup-credential-pickup)).
`worker` and `mail-dispatch` already mount the ParishSoft, Google Workspace
and Slack credential directories read-only, from their first start. Once a
target installer renames its tested key into place (`awaiting_ack`), the consumer that needs it reads the file from its own mount
within about 30 seconds and, when the bytes match the installed fingerprint,
records its acknowledgement through its own database login. Neither the
application nor an installer controls Docker. These initial ACKs retain
rollback files until atomic setup completion; they do not themselves make the
application configured. After all acknowledgements, the configuration
installer prepares/selects YAML and the scheduler queues the final worker.
That worker fetches fresh data for the selected financial periods and
atomically activates configuration, source and the configured marker. The
next progress refresh returns the Admin to the main portal. Then `worker` and
`mail-dispatch`, which started before their keys existed, each drain and exit
once (`consumer_readmission`, reason `setup_completed`), and Compose's restart
policy starts them again with their full set of tasks; nothing needs doing on
the server. The system remains in Testing; no live invitations are sent.

**Fallback.** If Finishing setup says a key is taking longer than expected
(10 minutes after its installation), check the `worker` and `mail-dispatch`
logs for `credential_pickup_overdue` or `startup_rejected`. After fixing the
cause, or when a credential has an individually overridden path (which keeps
a single-file mount and no automatic pickup), finish the step by hand: use
the same Compose file the deployment runs (`compose.json`, or the one it
already runs under; select exactly one file, not an overlay combination,
since Compose volume merging can retain a superseded configuration mount) and
the same explicit project name to recreate the entire `worker` and
`mail-dispatch` services with `up --detach --force-recreate`, then run
`acknowledge-credential` inside each actual recreated consumer using its
service configuration and each exact pending request UUID. Do not use
`compose run` for acknowledgement. See the
[whole-service acknowledgement protocol](stewardship-credential-installers.md).
A repeated acknowledgement is a no-op, so the fallback is safe even when the
service acknowledged at the same moment.

Progress refreshes do not renew the original login's idle or absolute deadlines.
If it expires or the Admin cancels before completion, the installer restores
only unapplied setup state; background owners drain and clean temporary source
work. A successful completion is never rolled back by the cancellation page.
Cancellation or expiry removes installed candidate files, and the consumers'
directory mounts show the removal, so no recreation is needed before another
setup attempt. Only if the fallback above recreated a consumer with an
individually overridden single-file mount, recreate it again from the same
Compose file after the target installers finish rollback: an existing
single-file bind mount can retain the removed file's inode. Verify the
consumers are healthy before another setup attempt.
Restarted services recognize the exact prepared-but-unapplied setup without
admitting ordinary work under mismatched YAML/SQL authority. The complete
initial-installation Compose demonstration remains under the Phase 2 gate.

Long-running production services use `unless-stopped`; one-shot offline profiles
and development services do not automatically restart. Explicitly stop online
services for maintenance so a crash restart cannot keep competing with offline
exclusion. Docker health status does not itself restart a live-but-unhealthy
service or authorize ingress. A web server that misses three health checks in
a row, a minute apart, raises the CRITICAL "Web server is not responding"
alert instead
([unresponsive web server](../specs/stewardship/background-processing/spec.md#unresponsive-web-server));
restart it, in a root shell, with
`docker compose -f COMPOSE_FILE -p PROJECT restart web`
([the two names](stewardship-deployment-runbook.md#commands-and-generated-paths))
and read its log, as
[Outside monitor](stewardship-launch-runbooks.md#outside-monitor) describes from
step 4. A hung probe in the scheduler is cleared by
restarting the scheduler. See the [Compose service reference](https://docs.docker.com/reference/compose-file/services/).

## Health, credentials and incidents

Public Caddy routes deny `/health/*` and `/metrics` before forwarding. Internal
liveness is intentionally separate from business/dependency readiness. Check actual
database schema/capacity, coherent authority, broker and private storage using:

```text
docker compose ... exec -T web pk-stewardship health --config WEB_CONFIG
```

The result contains fixed check names and booleans only: exit `0` means all checks
pass, `1` means a dependency check failed, and `2` means diagnostic admission failed.
Exit `3` means observation is incomplete: retry rather than treating unknown
dependencies as confirmed failures. Metrics use only fresh cached dependency
observations and omit unknown gauges instead of starting another readiness probe.
Do not route traffic away merely because a campaign/business readiness gate closes.
Runtime and proxy logs omit private request/header/query/error values; preserve
structured status/correlation evidence instead of enabling raw credential logging.
Every rendered service, `postgres`, `valkey` and `caddy` included, logs through
Docker's `json-file` driver capped at five files of 10 MB each (`max-size: 10m`,
`max-file: "5"`), so one noisy container keeps at most 50 MB and the whole
deployment about 550 MB (11 services at 50 MB each).
`docker compose ... logs SERVICE` therefore reaches back only as far as those
50 MB; durable evidence is in the database. Docker applies the cap when it
creates a container, so a deployment rendered before the cap gets it on the
next `retarget-image` and `up`, which recreate the containers.
Application-image services likewise get `oom_score_adj: 500` on that next
recreation, so under memory pressure the host's OOM killer takes one of them,
not PostgreSQL; `docker inspect -f '{{.HostConfig.OomScoreAdj}}' CONTAINER`
shows `500` for them, `600` for `caddy`, which comes back by itself within seconds,
and `0` for `postgres` and `valkey`.
Selected installer failures log `installer_request_failed`, using the durable
request UUID as the correlation ID and a closed database, credential,
configuration, filesystem or unexpected-failure category. A separate failed-pass
event records the loop's retry; neither event includes exception text or paths.
Readiness and metrics observations have short caches and bounded response waits;
a hung dependency cannot spawn unlimited monitoring threads. Their two possible
SQL observation connections per web process, plus the independent periodic
authentication observer, are included in the web login's connection limit.
Every login's limit, added up, is the deployment's connection total: 92 by
default ([database connection limits](../specs/stewardship/operations/spec.md#database-connection-limits)).
Mail-dispatch reserves its own execution/renewal
connections and receives only its individual SQL/Valkey
credentials plus the mail key inventory. The three provider credential installers
have outbound access for their bounded validation and setup delivery checks;
the other target installers, which are not started, have no route out.
System health's
[speed of the Family form](../specs/stewardship/admin-portal/spec.md#speed-of-the-family-form)
comes from Valkey counters that the web processes add to as they answer. It
needs no setup and no change to the Valkey ACL. After Valkey loses its data
the table starts again at 0. It also falls to 0 while Valkey can be read but
refuses writes, as with a full disk. "(not read)" in every check means that
web gets no answer from Valkey within 50 ms: see whether `health` reports
`valkey`, though a Valkey that is only slow still passes that check. To change
when the warning shows, change the three `FAMILY_SLOW_...` constants in
`runtime_health.py`, and the numbers in the help topic and the admin portal
specification, which a test compares.
Metrics omit dependency samples while no observation is available; readiness
still fails closed. A missing sample is not manufactured into a dependency-down
value. Loopback Host aliases are admitted only for internal health/metrics probes,
not ordinary application routes.

Every long-running service has a liveness check. Installer checks read only private
PID/start-time and recent-loop heartbeat evidence: a loop stuck beyond 90 seconds
is unhealthy, while a completed failed pass still proves liveness. Use
`exec -T SERVICE pk-stewardship installer-healthcheck` for either installer type.
Valkey liveness requires its ordinary unauthenticated ping denial; proxy liveness
checks only its local listeners. Neither is external-provider or campaign readiness.

The [credential installer guide](stewardship-credential-installers.md) controls
rotation and recovery. Metrics uses an independent public receipt, not a stored
token hash. After installation, recreate the **whole** web service and run its
operator confirmation command inside that container. An old inode, incomplete
worker cohort or one-off `compose run` container cannot acknowledge. Installers
cannot restart consumers and receive no Docker socket. Provider/key-retirement
validators remain unavailable until their owning features supply real validation.

Worker-cohort receipts and the supervisor PID file are intentionally private,
ephemeral files under `/tmp/stewardship-consumer` in the individual web container's
tmpfs and PID namespace. They are not durable deployment-root data and must not
be shared across deployments, mounted from a host directory or backed up.
Direct host Gunicorn/cohort operation is not a supported deployment profile;
use the admitted single-container supervisor and command. Durable configuration,
credentials, data and report paths retain their documented overrides.

If a required path has wrong ownership, unknown contents or a symlink, stop the
affected rollout and compare it with the intended mount inventory. Do not broaden
permissions, mount a whole credentials tree, reset a password or delete a journal
as a troubleshooting shortcut. Retry the matching durable operation or use the
authorized recovery procedure for the identified mismatch.

### The worker's source process

The `worker` container runs two processes: the main worker, and a source
process it starts itself for ParishSoft refreshes, the final setup load and
publishing census changes, so a refresh never holds up exports or operational alert collection behind it.
The source process uses the worker's own configuration, credentials, SQL
login and broker identity; the Compose files contain no extra service, and
`retarget-image` renders the same service list. Its log lines appear in
`docker compose ... logs worker` beside the main process's. Treat the two as
one service: stopping, recreating or acknowledging a credential in `worker`
covers both. When the source process exits, the main process stops too and
the container exits, so `worker` shows as not running (production restarts
it). A late source heartbeat is only logged (a `helper_timed_out` entry for
`source_helper` with the limit and how late it was); the worker stops only
after twice the probe's limit of silence, logged at `ERROR`; a source process that fails to start (for
example, an unreadable credential) looks the same as the worker failing to
start. A worker or mail-dispatch container that exits with status 70
stopped itself: either a consumer could not prove its last task's lease
renewal or helper stopped (a `task_failed` CRITICAL line in its log, after
a `renewal_drain` or helper timeout entry), or an export's read guard hit
its deadline (a `read_guard` timeout entry). When the source or second
mail process is the one that stopped this way, the container exits 1 (the
main process stops because its sibling exited), with the same CRITICAL
line from the sibling in its log. Production restarts it, a
sibling process is drained first, and the interrupted task recovers through
its lease; repeated exits on the same task end in that task's ordinary
recovery failure. The design and connection budget are in the background-processing
specification's
[worker queues and processes](../specs/stewardship/background-processing/spec.md#worker-queues-and-processes).

The `mail-dispatch` container also runs two processes by default: two mail
consumers on the same queues, each with its own batched Family mail helper,
so two messages are prepared and sent at a time. It is supervised the same
way, and its timeouts are logged for `mail_helper`. The
[Family mail dispatch guide](stewardship-family-mail-dispatch.md#two-mail-consumers)
describes it and the one-command fallback to one process.

### Task event retention

The worker's hourly maintenance removes the heartbeat and progress events
of background tasks that finished more than 30 days ago, looking back one
week past that each pass. After the worker was stopped for longer than a
week, catch up by hand: as the database operator login, call the prune with
a window that covers the outage, repeatedly, until it returns 0. Each call
takes at most 200 finished runs, and each has its own time limit:

```sh
docker compose ... exec -T postgres psql --username pk_stewardship_operator \
  --dbname DATABASE_NAME -v ON_ERROR_STOP=1 -c "SET statement_timeout = '30s'" \
  -c "SELECT public.stewardship_task_event_prune_v1(30, OUTAGE_DAYS, 200)"
```

`OUTAGE_DAYS` is how many days the worker was stopped, plus a week. Repeat
the command until it prints 0. A call stopped by its statement limit
changes nothing; run it again. Nothing else is removed: every task and its
claims, transitions, retries and outcome stay.

## Offline work and upgrade boundary

Stop web and every online installer/worker before offline work. Dependency
containers and the `caddy` proxy may remain running: the proxy holds no startup
interlock, reads no database, credential or runtime state, and while web is down
it serves its own maintenance page (see the
[deployment runbook](stewardship-deployment-runbook.md#upgrade)). The same stable
`startup.lock` inode is held shared for every other online process lifetime and
exclusively for offline work. A surviving
child retains exclusion; do not replace or unlink the lock file to force progress.
All invocations must use the same resolved runtime/configuration paths.

The steps for a locked-out Administrator are
[below](#when-no-administrator-can-sign-in); the next paragraphs explain its two
commands.

Preview the current verified policy and minimal proposed diff using the separate
offline profile before confirming a recovery:

```text
docker compose ... run --rm admin-recovery preview-admin-recovery --config RECOVERY_CONFIG --confirm-deployment UUID --target-email EMAIL
```

This displays deployment/parish identity, current Admin addresses, the normalized
target, before/after roles, manual provenance, and any explicit-deny access grant.
It does not create a recovery request or mutate policy. Its output contains
operator-visible email addresses; do not publish it as generic support diagnostics.
Its `form` is `users` once the configuration holds users
([#952](https://github.com/epiphany40223/parishkit/issues/952)); `name` is then
the target user's Name after recovery, the existing user's or, for a new user,
`--name` when given, else the address's local part. In that form a user has
one role, and `before_roles` and `after_roles` list the cumulative set that
role holds, as the security alert records it: an Administrator user shows
`administrator`, `ministry_leader` and `staff`. Pass the same `--name` to
both commands. A sign-in-rules configuration has no Name and refuses `--name`.
A Staff user who has the Family pledges designation can be the target like any
other: the designation comes off their entry, since an Administrator always
holds it.

`recover-admin` uses its separate operator profile, exact deployment/target
confirmation, operator attribution and the existing versioned additive-only
recovery engine. It cannot create an alternate login method, remove Admins or edit
general configuration. Supply `--operation-id`, `--operator-name`, `--reason`,
`--confirm-deployment`, `--target-email` and matching `--confirm-email`, and
optionally `--name` for a new Administrator user; there is no default yes. Before activation the command prints its current SQL-authoritative
preview, including on matching operation replay. Complete normal Google sign-in
afterward. Follow the
[normative recovery protocol](../specs/stewardship/operations/spec.md#offline-admin-access-recovery);
notifications retain their later delivery-worker owner; offline recovery does not
send provider email itself.

### When no Administrator can sign in

First rule out the simple causes:

- **Another Administrator can sign in:** they correct the **Users** page. Stop
  here.
- **Google shows an error, or the site says "Sign-in didn't finish":** check the
  server's date and time (`timedatectl`), then the
  [Google sign-in client](stewardship-launch-runbooks.md#replacing-the-google-sign-in-client).
- **The site says "No access with this account":** go on. Go on too if the only
  Administrator's Google account is lost.

These steps make one Google address an Administrator. The parish must have
agreed to it. They remove and change no other user and no setting, but everyone
in the Admin portal must sign in again. The site is closed for some minutes;
email that falls due waits and goes out afterwards. So don't do this while
Family email is being sent. *Not tried by hand.*

Work in a root shell (`sudo -i`): `docker compose ls --all` shows the project
and its Compose file, and `docker compose ...` below means
`docker compose -f COMPOSE_FILE -p PROJECT`.

1. On a server with the updater, do step 1 of
   [its section](stewardship-deployment-runbook.md#on-a-server-with-the-updater),
   so that no update runs or starts.
2. Get two values. The first command prints the deployment's `UUID`, the second
   a new one, `NEW_UUID`. `RUNTIME_ROOT` is `/opt/parishkit`, unless yours
   differs:

   ```sh
   jq -r '.deployment' RUNTIME_ROOT/config/deployment/bootstrap.json
   cat /proc/sys/kernel/random/uuid
   ```

3. Write down which services run (`docker compose ... ps`), then stop all but
   `postgres`, `valkey` and `caddy`. Leave out a name that `ps` doesn't show:

   ```sh
   docker compose ... stop web worker scheduler mail-dispatch config-installer \
     credential-installer-google-workspace credential-installer-parishsoft \
     credential-installer-slack
   ```

4. Preview. `RECOVERY_CONFIG` is
   `RUNTIME_ROOT/config/services/admin-recovery.yaml`, and `EMAIL` the Google
   address:

   ```sh
   docker compose ... run --rm admin-recovery preview-admin-recovery \
     --config RECOVERY_CONFIG --confirm-deployment UUID --target-email EMAIL
   ```

   It changes nothing. If it shows `"already_granted": true`, that address is an
   Administrator already and the cause is another one: go to step 6. If it says
   "Offline and online services cannot overlap", something still runs, perhaps
   a backup: look with `docker ps`, let a backup end, and repeat.
5. Do it. `NAME` and `REASON` go into the site's records:

   ```sh
   docker compose ... run --rm admin-recovery recover-admin \
     --config RECOVERY_CONFIG --confirm-deployment UUID \
     --operation-id NEW_UUID --operator-name "NAME" --reason "REASON" \
     --target-email EMAIL --confirm-email EMAIL
   ```

   It must end with `"recovery_applied": true`. If the connection was lost, run
   the same command again, with the same `NEW_UUID`: that is safe. If it
   refused, correct what it says and use a new one.

   **To give up** after the preview or a refusal, go to step 6: it opens the
   site as it was.
6. Start what you stopped, and nothing that did not run before. `start` keeps
   each container's settings. First `docker compose ... start web`; once
   `docker compose ... ps web` says `healthy`, `docker compose ... start` with
   the other names.
7. On a server with the updater, do its section's step 6.
8. Sign in with that address. A security email to the earlier Administrators
   and the new address, and an entry "Administrator added to an exact address"
   on Home, are expected: tell them that it was you. Look at the entry: it must
   name the address you gave, and you must know of no other such entry. Only
   then delete the address that is no longer used on the **Users** page.
9. Open **System health**. If a backup was due in these minutes, it did not
   run: take one. Look at **Mail** too: starting the services lifts a halt
   unseen and tries an email again. If it says **Halted**, follow
   [mail-provider outage](stewardship-launch-runbooks.md#mail-provider-outage).

### Upgrades and role limits

An upgrade changes the image of a provisioned deployment and re-renders its
generated documents: `pk-stewardship retarget-image --config CONFIG --image IMAGE`
rewrites the rendered topologies, per-service configurations and ingress
document that differ, and the provisioning record, for a newer approved
digest under the offline startup exclusion, refusing any difference in the
recorded deployment inputs, as the
[release image guide](stewardship-release-image.md) explains. It starts
nothing; the operator runs the [backup](stewardship-backup-runbook.md) first,
stops the online services, retargets, and starts the services again, in the
order the [deployment runbook](stewardship-deployment-runbook.md#upgrade)
gives. A release that changes the schema or a runtime grant also needs the
migration profile and `database-grants`; the new image's `upgrade-check`
command renders the read-only query that tells, from the live database,
whether either would change anything. On a configured deployment both
admit the change only when a backup completed within the last 24 hours is
recorded, and otherwise refuse with the generic offline-refusal error and
exit status 2. The first-deployment command is not a backup
bypass. An incompatible schema requires the approved restore path, not an
older image pointed at a newer database. Keep credential escrow separate from
ordinary backup output and retain the matching key material. Automated
upgrade readiness checks beyond `upgrade-check` remain deferred by the
pre-production policy.

Every login's connection limit is `role_limit()` for the runtime budget
([database connection limits](../specs/stewardship/operations/spec.md#database-connection-limits)).
Since #2333, `database-grants` is the role-limit upgrade: it verifies the
deployment/database and role ownership markers, checks every other
attribute of each owned login against provisioning (any other difference is
still refused, never repaired), changes only the mismatching connection
limits, and reapplies runtime grants after migrations; the scripted upgrade
runs its `--limits-only` form before the migration
([connection limits](stewardship-deployment-runbook.md#connection-limits-2333)).
The earlier one-time `ALTER ROLE` steps for the worker's and mail
dispatch's limits (#339) are covered by it. Do not relax the checks or
adopt an unrelated role to work around a mismatch; retargeting the image
alone does not change role limits.
This note grants no production upgrade or destructive development reset
permission.

Before authorized real TLS issuance, verify DNS resolves to the VM, public TCP
80/443 reach only Caddy, no database/broker port is published, and the Google origin
and redirect URIs match. Caddy owns only its `/data` and `/config` persistent stores
plus temporary storage; preserve that certificate/ACME state on replacement.
The local-CA test proves persistence/isolation, not real ACME issuance or renewal.
Never erase certificate state as a default recovery action; restore the approved
matching state or explicitly reissue under the operator's certificate policy.
