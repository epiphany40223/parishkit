# Stewardship credential installer protocol

This Phase 1B implementation extends the historical
[secret-request storage increment](stewardship-secret-requests.md) with the
[architecture's replacement contract](../specs/stewardship/architecture/spec.md#configuration-and-secrets).
It is not a production launch or an Admin credential-editor completion claim.
The [Phase 1B checkpoint](stewardship-phase-1b.md) tracks remaining scope and reviews.

## Which installers run

Only the installers for ParishSoft, Google Workspace and Slack are started: the
setup wizard and the Integrations pages send credentials to no other. The
other nine are defined in the Compose file under a profile of their own name,
and nothing starts them
([operations specification](../specs/stewardship/operations/spec.md#runtime-storage)).
What this guide says about running and restarting an installer is about those
three. For the others:

| Credential | How it is replaced |
| --- | --- |
| Google sign-in client | by its file: see [Replacing the Google sign-in client](stewardship-launch-runbooks.md#replacing-the-google-sign-in-client) |
| Backup public key | by its file, as the [backup runbook](stewardship-backup-runbook.md#replacing-the-key) says |
| Django signing, general encryption, Family code and link keys | not yet: see [Replacing a stored key](../specs/stewardship/architecture/spec.md#replacing-a-stored-key) |
| Metrics token | no page or command does it |
| Backup target | not used: the off-site uploader uses the Workspace key |

## Queue and file ownership

The PostgreSQL request/staging tables are the target-specific queue. Broker task
bodies do not contain candidate credentials or ciphertext. A request and its
target-key-sealed staging row commit atomically; identical retries compare the
safe candidate fingerprint, not randomized encryption bytes. Request UUIDs,
staging references and terminal metadata cannot be rebound to later requests.

The web database role can insert sealed staging and read only its non-secret
metadata columns. It cannot select ciphertext or advance installation states.
Row-level security limits an installer to its own target. The installer admission
check requires the actual login and effective SQL role to match exactly, rejects
superuser/bypass/role-membership/schema-create authority, and rejects grants on
unrelated tables. Audit attribution uses only the active configuration UUID and
Parish identity columns; the installer cannot read campaign answers, configuration
contents or audit payloads. Production provisioning of these grants remains
OPS-02/OPS-04 work; tests create and remove their own disposable restricted roles.

`CredentialInstaller.from_configuration` validates real kernel mounts and SQL
identity before loading the one target handoff private key. Queue operations
repeat the SQL identity check; the full grant inspection runs on every new
connection, including reconnects, and again each time five minutes have
passed, as the
[installer idle polling](../specs/stewardship/operations/spec.md#installer-idle-polling)
rules describe. The existing
[runtime storage rules](../specs/stewardship/operations/spec.md#runtime-storage)
control actual mounts. No role string or request UUID grants filesystem access.

## Durable replacement sequence

| Request state | Durable meaning |
| --- | --- |
| `staged` | Bound expiring sealed candidate, awaiting the matching installer |
| `testing` | Target installer owns validation; the working file is unchanged |
| `installing` | Tested fingerprint and sealed rollback journal precede file replacement |
| `awaiting_ack` | Atomic owner-only replacement completed; candidate staging is scrubbed |
| `cleanup_pending` | Applied, failed, cancelled or expired outcome is decided; cleanup remains |
| Terminal outcome | Staging is scrubbed and terminal checkpoint/audit committed |

The target's owner-only directory holds a nonblocking exclusive file lock and
an atomic private journal. The journal seals both the candidate and previous
working bytes to the target key, with different candidate/rollback contexts.
It never stages plaintext outside the selected working credential file. Database
transactions are short and do not enclose provider validation or filesystem IO.

A rename can succeed before an fsync or caller failure. Retry reconciles the
actual selected fingerprint against the journal; it does not assume an exception
means no write occurred. Unknown file fingerprints are preserved and block
completion. The old credential is restored on failure or unacknowledged expiry,
before the database reports a terminal outcome. Cancellation is accepted while
still staged; it cannot race a replacement already being installed.

Provider adapters signal transient validation failures with the fixed-message
`CredentialValidationUnavailable` exception. The request retains its sealed input
and `testing` state; OPS-04 retries with bounded backoff until ordinary expiry.
A false validation result or other validation failure is terminal. Provider
exception text is never part of the receipt or retry diagnostic.

Each consumer acknowledges through its own authenticated SQL login. Wrong-role,
wrong-target, wrong-fingerprint, expired and out-of-state acknowledgements fail.
The immutable acknowledgement and audit commit together. The frozen consumer set
must equal the complete target mount registry; neither web input nor raw SQL can
select only some consumers. Every required consumer
must match before the request can decide `applied`. That decision commits before
rollback ciphertext is destroyed. A crash after the decision replays using its
database acknowledgement instant, so later expiry cannot reverse an already
approved replacement. A scrubbed file journal is released only after the terminal
database receipt is durable; restart reconciles any remaining journal first.

## Metrics receipt privacy

Phase 1C implements the operations specification's
[metrics credential privacy contract](../specs/stewardship/operations/spec.md#observability-and-health)
with a versioned private `metrics-bearer` JSON file. Its bearer token and public
receipt are generated independently. `credential_receipt(value, "metrics")`
returns that opaque receipt, not a hash of the token or credential document.
Intake, durable status and consumer acknowledgements use this receipt; current
and previously used metrics receipt identifiers cannot be reused for a replacement.

The isolated local file journal still verifies exact working bytes and seals
rollback material. Its private byte hashes never cross the metrics database
boundary and are excluded with credential storage from logs, support bundles and
ordinary backups. The installer checks both the public durable receipt and the
private file receipt before cleanup. This avoids weakening atomic-rename or
rollback verification to a comparison of public labels alone. Consumers parse
the file and use only its token for bearer authentication.

Real restricted-role tests cover application, receipt-reuse refusal and expiry
rollback, and inspect durable request/checkpoint/staging/acknowledgement/audit
rows for token and token/file-hash leakage. Whole-consumer recreation and
operational acknowledgement are now covered by the
[Phase 1C consumer checkpoint](stewardship-phase-1c.md#credential-consumer-integration-checkpoint).

## Interrupted-installer recovery

OPS-04 must continually poll the queue of every target whose installer
[runs](#which-installers-run), including staged
expiry and cancelled-request cleanup, and alert on a stopped installer or stalled
queue. There is intentionally no alternate web/scheduler ciphertext-cleanup role.
An expired or cancelled request, including one still at `staged`, remains reserved
until its matching installer
finishes rollback or acknowledges its already committed result. This is deliberate:
expiry alone cannot prove which credential file or consumer state is selected.

If the installer is unavailable, the operator first restores that target service's
documented SQL login, private handoff key, owner-only journal directory and file
mounts. Restart the same target installer and replay the original request UUID;
do not stage a replacement under a new UUID or delete the pending receipt. Its
normal reconciliation handles crashes in `testing`, `installing`, `awaiting_ack`
and `cleanup_pending`, including expiry, without a privileged SQL state bypass.

One change needs no journal: an `applied` decision in `cleanup_pending`, with
the working file already holding that request's own key. A backup set made
before 1.56.0 can hold it, because its database and its credential files could
be from different moments; since then a backup starts again when a credential
file changes under it. The installer then only records the outcome.

Such an old set can also hold a working file that is a key which its database
had not finished recording. The installer refuses that file on every pass, and
the change is never undone by itself. The
[runbook](stewardship-launch-runbooks.md#replacing-a-provider-credential) says
how to put the previous key's file back; the installer then records the change
as expired.

Otherwise, if required journal/key material is missing, or the working file has
an unknown fingerprint, stop target replacement and recover the matching files
and database from the operator's consistent backup/escrow evidence. Preserve
the unexpected files for investigation. Never force `applied`, clear the uniqueness reservation,
disable triggers, or overwrite an unrecognized working credential to unblock the
UI. Operational command assembly and its restore runbook remain OPS-04/OPS-06.

The closed `credential_handoff_key_mismatch` event identifies a mounted handoff
key that differs from the immutable public discovery record. Check the emitting
installer's service identity, restore its original matching handoff key from
the deployment's protected escrow, and restart that same target. Do not regenerate
the key, edit the publication row, or discard sealed requests. This is distinct
from an ordinary mount/grant startup failure: replacing the advertised public
key would make retained ciphertext unreadable. Handoff-key rotation requires
its own reviewed migration protocol and is not supplied by credential replacement.

The Phase 2 replacement form provides a one-hour installer/consumer window from
first submission; exact retries retain that original deadline. After installation
and all consumer acknowledgements, select the resulting configuration fingerprint
before submitting another replacement. Intake rejects a stale predecessor so
that cancellation can always retain the actual installed working credential.

## Runtime integration boundaries

The internal consumer hook attests the credential bytes loaded by a whole
single-instance Compose service, not one arbitrary child process. Its owning
runtime supervisor must wait for all children to load the same replacement.
Individual file bind mounts retain their original inode: replacing the host file
does not update that mount. A consumer with such a mount must be recreated and
then confirmed with the operator command below; a reload signal alone is
insufficient. The ParishSoft, Google Workspace and Slack consumers avoid this by
mounting the target's directory instead (see
[replacing an integration key](#replacing-an-integration-key-from-the-web) and
the operations specification's
[setup credential pickup](../specs/stewardship/operations/spec.md#setup-credential-pickup)).
The installer does not mount the Docker socket or get authority to restart
other services, and no consumer gets authority over another service.

Phase 2 connects provider-specific validation/testing, handoff-key provisioning,
whole-service startup and current-Admin/CSRF web admission. The
internal orchestrator requires the compiled target-specific validator; it never
supplies a production always-successful validator. Initial installation follows
the [runtime setup protocol](stewardship-runtime.md#first-database-and-application-startup):
the consumers acknowledge setup's keys from their directory mounts as in step 4
below, with host-side recreation and the operator command kept as the fallback,
rather than granting web access to Docker.
Keyring retirement additionally needs the separate online-migration and retained-
backup compatibility workflow; successful file replacement does not retire keys.

Phase 1C now supplies the target-specific process loop and metrics validation,
plus an operator-only whole-web acknowledgement command. For the supported
single-container web topology, stop/remove and recreate the complete service
using `docker compose ... up --detach --force-recreate web`, then execute
`pk-stewardship acknowledge-credential --config <web-config> --request-id <UUID>`
inside that service with `docker compose ... exec -T web`. Both run in a root
shell, and `...` is the deployment's Compose file and project
([Commands and generated paths](stewardship-deployment-runbook.md#commands-and-generated-paths)).
Do not use `compose run` for this
confirmation: its new process namespace has no live service cohort. All workers
must have completed admission with the replacement loaded. The command refuses
multi-container replica configurations; no partial service acknowledgement is
inferred. Provider consumers use the same whole-service proof described below.

Phase 2 extends the same command to the single-process `worker`, `scheduler`
and `mail-dispatch` services. Recreate the complete affected service, then run
`pk-stewardship acknowledge-credential --config <service-config> --request-id <UUID>`
with `docker compose ... exec -T <service>`. The command repeats runtime admission
and verifies that the original live process published matching loaded receipts;
it cannot publish readiness for itself or substitute a newly opened file for
that proof. The consumer SQL role can acknowledge its required targets but cannot
read sealed staging or change credential-installation state. Mail-dispatch
acknowledges its own Workspace consumer, never a different service. These
commands do not enable live campaign mail delivery.

## Replacing an integration key from the web

An Administrator replaces the ParishSoft API key, the Google Workspace
service-account key or the Slack bot token on that integration's settings page,
in the same form as its settings. No server step is needed. **Save** first
opens a confirmation that names the new key only by its last characters and
lists any other setting saved with it; **Apply** then sends the key:

1. Applying seals the key for the target's installer immediately; it is never
   shown again.
2. The same web request records the configuration request that will select the
   new fingerprint, together with any changed settings the key was checked
   against, such as a new Slack channel. (The ParishSoft organization is
   chosen once, in the setup wizard, and never changes: the page names it
   "Name (ID)" as text above the key, and a new key must reach it; see the
   [Admin portal spec](../specs/stewardship/admin-portal/spec.md#parish-and-integration-configuration).)
   If the request cannot be recorded for any reason once the key is staged,
   the staged key is cancelled, unless its check has already begun.
3. The target's installer checks the key with the provider, using exactly those
   settings, and renames it into place (`awaiting_ack`). A rejected key fails
   the request; the previous key stays in use, and the settings saved with
   the rejected key are not applied. A check that has not finished an hour
   after the save expires, and the installer undoes it.
4. `worker` and `mail-dispatch` mount these three targets' credential
   subdirectories read-only, not the single file, and every task rereads the
   file. Each consumer checks every 30 seconds for an installed request it
   must acknowledge. When the file it reads matches the installed fingerprint,
   it records its acknowledgement through its own database login, exactly as
   the operator command below would, and republishes its loaded receipts.
   Setup's first keys are acknowledged the same way: the initial topology
   mounts the same directories, still empty, so a consumer started before
   setup sees the first key appear.
5. The installer finishes the replacement, and the configuration installer,
   which held the selection request as retryable while the replacement was in
   progress, applies the new fingerprint and settings. It holds and refuses
   them the same way when the fingerprint is unchanged, that is, when the
   current key is pasted again with a new mailbox or channel. The receipt it
   needs is that save's own, never an earlier one for the same key. It stops
   waiting five minutes after the key change's deadline
   (`integration_selection.INSTALLER_GRACE`): a running installer has undone
   the change by then, so this one's is stopped or failing. It then refuses
   the selection request (`invalid_candidate`) and goes on with its queue. The
   key change itself stays pending until its installer runs again. That
   installer can no longer install the key, since after the deadline the
   database takes no acknowledgement and no decision that the key is applied;
   it puts the previous file back if the new one was in place. A change that
   is already `cleanup_pending` as `applied` is the exception: it is final, so
   its selection waits for the installer to record it.

The settings page shows one plain-language line about the latest change:
checking, switching, updated, not accepted (that save changed nothing) or
given up on because the installer did not finish. It updates by itself while
the key is checked. When the current key was accepted but the settings saved
with it could not be applied, it asks for that change again. Request states and fingerprints are in the audit log. `pk-admin
get integration_status target=parishsoft` (or `target=google_workspace`,
`target=slack`) reads the same line as the page.

Once the installer renames the new key into place, every consumer compares
the file with the selected fingerprint, so the integration stops until the
selection applies. If the selection fails for good (for example `stale_base`,
when another settings change on the same base was applied first), the page
shows an error saying what is stopped, with a **Finish switching to the new
key** button. Its confirmation, in a dialog on the same page, selects the key
on the current settings, and any Administrator may
apply it. Only the settings the provider checked the key with, such as the
Slack channel, are carried over, merged onto the current
settings, so a newer change to anything else, such as the refresh schedule,
is kept. This also works when no selection was recorded (the web process
stopped in the middle of the save, for example), and when the mailbox or
channel was changed since: the switch puts back the one the key was checked
with. The confirmation lists every setting the switch would
change. A Google Workspace key is also checked with the Outgoing email
addresses, which the switch never changes: if they were changed since, it is
refused as out of date until the old addresses are put back. When the save
added the integration, the whole new record is added again. A switch that would
change the ParishSoft organization is refused in that dialog ("The ParishSoft
organization is Name (ID) and can't change after setup."), and the
configuration installer refuses such a change from any path
(`invalid_candidate`). Meanwhile
Family and operational mail treat the mismatch as a hold, not a failure:
while the latest Workspace key change is in progress, or installed with the
file's fingerprint but not selected, a message is deferred in the
`RECONCILING` phase without charging its attempt budget, like a sending-limit
hold. The hold is not silent: the Admin home page shows the same error for
every integration in this state, and once a key has been installed but
unselected for 15 minutes, or its change was given up on with the new key
still in place, the consumer holding for it logs `installer_request_failed`
at ERROR with `failure_kind` `credential_switch_unfinished`, at most hourly
per key in each process. That is the structured process log: the mail-dispatch login may write only timeout
events to the operational log table, and widening that is a schema change
(each login's list is in the operations specification).
ParishSoft refreshes are refused (`SOURCE_CREDENTIAL_FAILED`) and run
again on schedule after the switch. There is no stand-alone "replace
credential" page any more: it staged a key with nothing to select it, which
always ended in this state. A compose file generated before this change still mounts the single
file; regenerate the compose files and recreate `worker` and `mail-dispatch`
once to gain the directory mounts. Until then the operator command below still
works. Only the default `credentials/<target>/credential` layout gets a
directory mount; an individually overridden credential path keeps its
single-file mount and the operator command.

### Slack after setup

Slack is optional and can be set up, replaced or removed at any time from its
settings page. Saving a channel ID with the app's bot token adds the Slack
integration together with its first key in one configuration request; the key
is checked and installed as above. The configured `worker` always mounts
Slack's credential directory, even before Slack is set up, so `compose.json`
and `compose-slack.json` now render the same mounts and no Compose switch is
needed. Removing Slack is an ordinary previewed configuration change; new
Slack alerts stop, and the old key file remains until Slack is set up again.
After removal the page shows no key-change line, only "Slack is not set up".
The old key cannot bring Slack back: selecting it again is refused and its
details page no longer offers **Finish switching**, so Slack returns only with
a newly pasted token that the provider checks. (The leftover file itself stays
until then; only its installer may change the credential directory.)
Setting Slack up again is the same one-step save: the new key names the
leftover file as its predecessor (the latest applied key for the target), and
the added record reuses Slack's earlier record ID, because integration
identities stay stable across configuration history. The off-site backup
folder reuses its record ID the same way when it is turned on again. If the
add's own selection fails, the page shows the "switching did not finish" error
above, and **Finish switching** repeats the whole add. If the add was never
recorded, there is nothing to repeat: the page says that the key was accepted
but Slack is not set up, and asks for the channel and the token again.

## Verification

The [file protocol tests](../../tests/stewardship/test_credential_files.py)
exercise bounded private files, sealed rollback, journal swaps, competing locks,
validation failures, expiry and post-rename recovery. The
[restricted-role integration tests](../../tests/stewardship/database/test_credential_isolation_postgresql.py)
exercise actual PostgreSQL role/RLS/grant boundaries together with private files,
consumer acknowledgements, cleanup and crashes before/after durable decisions.
They use only synthetic credentials and an explicitly disposable database.
Run them with the [database test profile](stewardship-database-tests.md).
The application image's real-kernel mount proof is separate from these database
checks; neither alone proves production service provisioning is complete.
