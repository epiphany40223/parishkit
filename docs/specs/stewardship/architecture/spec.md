# Stewardship application architecture

This specification defines the technical architecture and cross-cutting
security/nonfunctional behavior. Domain records and workflows are defined by
the [data specification](../data/spec.md); deployment details are extended by
the [operations specification](../operations/spec.md).

## Technology and component model

The application targets Python 3.12 or newer and uses the maintained patch
release of Django 5.2 LTS. PostgreSQL 18 is the only supported production
database. Celery 5.6 executes asynchronous work with Valkey as broker/cache;
the current baseline is the official Valkey 9.2 image at its latest
supported security patch release. Celery and its Python client retain
their Redis-named transport/URL scheme because that is the protocol adapter's
name. PostgreSQL, not Valkey, remains authoritative for schedules, outbox
messages, job state, every Admin and Family session, and application data.
Valkey holds only broker, cache, and rate-limiter state, plus the single-use,
one-minute [Open form](../reports/spec.md#open-form) hand-off; its
restart or eviction never invalidates an authenticated session (a lost
hand-off only means choosing Open form again).
Valkey is selected for its BSD-3-Clause licensing and Redis-protocol
compatibility. Upgrades may advance only after the broker, result-independent
task dispatch, cache, atomic limiter scripts, expiry, restart, and outage
behaviors pass the integration suite against the candidate image.

The web UI uses Django templates and progressive enhancement, except that the
Admin portal [requires
JavaScript](../ui-conventions/spec.md#javascript-requirement). Small,
self-hosted JavaScript modules manage the Family wizard, inline validation,
browser-timezone rendering, and interactive charts. It is not a separately
deployed single-page application. Static assets are versioned and served by
the reverse proxy in production. Rich text uses a self-hosted WYSIWYG editor
and is sanitized on input and output.

Production Compose contains:

- `web`: Gunicorn-hosted Django application, always one container (the
  renderer refuses a runtime budget with more replicas);
- `config-installer`: the only online service with write access to the Stewardship
  configuration-authority directory;
- target-specific `credential-installer-*` workers, each able to decrypt only
  its own staged replacement and write only its own credential subdirectory
  (three of the twelve
  [are started](../operations/spec.md#runtime-storage));
- `worker`: general Celery workers for polls, rendering, exports, publication
  and cleanup, with ParishSoft source work on a second process in the
  same container (see
  [worker queues and processes](../background-processing/spec.md#worker-queues-and-processes));
- `backup-worker`: a one-shot profile with read-only access to the database's
  data and to the configuration, credentials and media trees, write access
  only to the backup sets, its own run and request records and the operational
  log, and the public key that backups are sealed to, on its own internal
  network with no route out
  ([#235](https://github.com/epiphany40223/parishkit/issues/235));
- `backup-uploader`: the one-shot off-site uploader, which alone copies the
  sealed sets to the configured Google Drive folder with the same Google
  Workspace key that `mail-dispatch` uses, from its own network plus
  `application-egress`
  ([operations](../operations/spec.md#logins-and-their-sources));
- `mail-dispatch`: a dedicated Celery worker for provider submission;
- `token-key-rotation`: a planned maintenance profile, not rendered yet, that
  alone will replace link-token private keys
  ([replacing a stored key](#replacing-a-stored-key));
- `scheduler`: exactly one scheduler process that materializes due work;
- `postgres`: PostgreSQL with a durable volume, accepting each SQL login only
  from the network identity of the service that uses it
  ([database connection sources](../operations/spec.md#database-connection-sources));
- `valkey`: broker/cache with a durable local volume, though task correctness
  cannot depend on broker persistence;
- `caddy`: Caddy on ports 80/443 with durable ACME state;
- `migration`: a one-shot maintenance service (profile `migration`) that applies
  forward migrations and then exits;
- `database-provision`: the operator's one-shot profile that creates the SQL
  logins and applies their grants as the database superuser
  ([logins and their sources](../operations/spec.md#logins-and-their-sources));
  and
- `admin-recovery`: the operator's one-shot profile for
  [offline Admin-access recovery](../operations/spec.md#offline-admin-access-recovery).

Initial provisioning uses the separate operator-only, one-shot
[offline bootstrap profile](../operations/spec.md#offline-bootstrap-profile).
Its narrowly scoped write exception does not expand online service mounts.

Of the application's services, only `web`, `worker`, `mail-dispatch`,
`backup-uploader` and the ParishSoft, Google Workspace and Slack credential
installers have a route out (`application-egress`). The scheduler,
`config-installer`, the other installers and every other one-shot profile
have none.

A provisioned Development site uses the same service topology without
Caddy/TLS. It can bind-mount the checkout's source into the Python containers
(`provision-runtime --checkout`), and its `web` reloads when that source
changes. The checked-in development Compose files start only `web`,
PostgreSQL and Valkey. Development supports Linux, macOS, and Windows Docker
hosts. The local mail catcher belongs to the separate
[LOCAL profile](../local-environment/spec.md#the-local-deployment-profile).
Neither Development nor LOCAL may create an authentication bypass that can be
enabled in production.

## Package boundary

Campaign code lives under `src/parishkit/stewardship/` as one Django project
with cohesive apps for accounts/configuration, source data, campaigns,
responses, workflows, reports, jobs, and audit.

Only service-level capabilities become general ParishKit code:

- ParishSoft v2 idempotent `PUT` contact operations (the family-change feed
  adapter was removed with quick updates in
  [#1147](https://github.com/epiphany40223/parishkit/issues/1147));
- reusable validation/normalization needed by more than one tool;
- provider-neutral email improvements; and
- generic safe export helpers when they have no campaign semantics.

The application reuses `parishkit.cli`, `parishkit.config`,
`parishkit.parishsoft`, `parishkit.retry`, `parishkit.logging`,
`parishkit.email`, Google credential helpers, and runtime path helpers. The
console entry point and deployment-YAML layer use the shared CLI/config option,
loading, validation, and path behavior rather than reimplementing it. Campaign
models, authorization, content slots, reports, and workflows must not leak into
general modules.

## Public interfaces

The human-facing interface consists of:

- `/`: Family code entry or campaign-status page;
- `/access/<token>`: opaque email-link exchange, immediately redirected to a
  token-free Family URL after a session is established;
- `/family/...`: authenticated wizard steps and final submission endpoint;
- `/files/<token>`: unauthenticated hosted files for parishioners, defined by
  [hosted files](../hosted-files/spec.md#public-serving);
- `/branding/<uuid>.png`: the parish's retained branding images, served
  without sign-in once setup is complete;
- `/about/`, `/privacy/` and `/terms/`: the public About, Privacy policy and
  Terms of use pages, defined by
  [public information pages](#public-information-pages);
- `/status`: "ok" or "not ok" for an outside monitor, defined by
  [operations](../operations/spec.md#status-for-an-outside-monitor);
- `/admin/login`: Google-only login;
- `/admin/...`: every administration page, JSON/HTML partial endpoint, export,
  and job detail.

Health and metrics are internal operational interfaces, not public interfaces.
Their authoritative paths, response disclosure, caller, authentication, and
ingress behavior are defined only by
[operations](../operations/spec.md#observability-and-health).

There is no public REST/GraphQL API. Internal browser endpoints use the same
cookie session, authorization, CSRF, rate limits, and audit policy as their HTML
pages. They return stable machine-readable validation errors but are not a
supported third-party contract.

The package exposes a `pk-stewardship` console entry point and thin executable
wrapper. Subcommands cover bootstrap, configuration validation, migration,
health diagnostics, backup, Admin-access recovery, and restore. Operator secret
escrow is deferred (see the [v1 launch
scope](../../../plans/stewardship/v1-launch.md#reduced-for-v1)).
Web-serving and worker commands remain container entry points that import
package code. Campaign purge is retired: no page or command offers it
([One campaign per installation](../spec.md#one-campaign-per-installation)).

The host-only [Admin automation interface](../admin-automation/spec.md)
(`pk-stewardship admin`) reaches Admin portal actions from inside the web
container by running the pages' own views in process, under the same
authorization and audit as the pages. It is neither a public API nor a
network listener.

## Configuration and secrets

Configuration and runtime state are intentionally distinct:

1. **Deployment configuration**: YAML/environment values required before the
   database is reachable, such as database/broker hosts, public origin, trusted
   proxy count, and credential-file paths.
2. **Parish configuration authority**: schema-versioned YAML below
   `<root>/config/stewardship/`. It contains parish profile, non-secret
   integration settings, Admin portal users and their roles, campaign definitions,
   content, schedules, share options, Ministry/fund mappings, and other parish-
   specific operational settings. Immutable version documents are selected by
   an atomically replaced active manifest; stable IDs make list entries and
   cross-references mergeable and auditable.
3. **Secret material**: files below `<root>/credentials`, written atomically as
   owner-only files. This includes Django signing/general-encryption keys,
   private email-link token keys, Google OAuth client secret, Workspace service-
   account JSON, ParishSoft API key, Slack bot token, and the public key that
   backups are sealed to (not itself secret). A separate backup-target
   credential has a place and an installer but is never installed or read:
   the off-site uploader uses the Workspace key. The
   private key that opens backups is held off-host and never belongs to this
   directory.
4. **PostgreSQL runtime state and applied snapshots**: runtime mode/lifecycle,
   current-campaign pointer, source data, submissions, jobs, workflow decisions,
   sessions, and audit remain database-authoritative. PostgreSQL also holds an
   immutable canonical copy and normalized materialization of each applied YAML
   version so transactions and historical campaigns can refer to an exact
   configuration. Those rows cannot be edited independently and are not a
   second configuration authority.

The Admin UI remains the normal configuration editor. A save creates an
optimistically versioned `ConfigurationChangeRequest` against the active YAML
digest; web and ordinary workers have no writable configuration mount. The
dedicated installer renders and schema/cross-reference-validates a candidate,
writes/fsyncs an immutable version document, prepares its database
materialization, atomically switches the active YAML manifest, and then
activates the matching database snapshot. Only after both sides report the same
digest does the UI call the request applied.

From just before the switch until the activation has ended, the installer's
session holds the [work-order lock](#work-order-lock-scope), and it checks the
candidate once more under it
([#4091](https://github.com/epiphany40223/parishkit/issues/4091)). So no
batch of emails can begin in between that would make the database refuse to
replace its schedule; a change that finds an email being sent waits, with the
manifest untouched. If the activation fails for any other reason, the
installer selects the previous manifest again, and the request stays
`prepared` and is tried again, unless the refusal is recorded as final. When
the database goes on refusing a change that passes every check for 15 minutes,
the installer records it as failed, so that it no longer holds up later
changes; waiting for an email and a database that can't be reached don't
count. In each case the site goes on with the settings it had.

A crash is recovered idempotently
from the request, prepared snapshot, and active-manifest digest: the next pass
activates the selected version or, when the database refuses it, selects the
previous one again. While they
differ, readiness and configuration-dependent mutations/background work fail
closed; no process silently chooses one copy. Rollback creates and applies a
new YAML version derived from a prior version rather than mutating history.
Selected-but-unapplied cancellation is limited to the journaled
[exceptional end-edit and initial-setup aborts](../data/spec.md#parish-and-integrations).
Neither can rewind an applied version or act as general configuration rollback.

Deployment configuration required to reach PostgreSQL is changed by the
documented operator workflow, not the web installer. Dynamic runtime state is
never exported to YAML merely because it names a parish or campaign.

Of an installed secret, secret UI controls show only whether it is set up, the
state and time of a recent or unfinished change and, for the backup encryption
key, its public key's fingerprint. They never return an existing secret.
Replacement is
submitted over the authenticated TLS page, immediately sealed to the public
handoff key for that secret type, and retained only as an expiring ciphertext
linked to a `SecretReplacementRequest`. The web process does not retain
plaintext or possess a handoff private key. The matching target-specific
installer decrypts in memory, validates/tests the candidate, atomically replaces
the owner-only file, records the safe fingerprint, and destroys staged
ciphertext. Consumers acknowledge the new fingerprint before the UI reports
success. Failure or expiry destroys staging and leaves the old working
credential installed. The authoritative mount and cross-target isolation rules
are defined only by
[operations](../operations/spec.md#runtime-storage). Every path defaults below
`PARISHKIT_ROOT` or `/opt/parishkit` and remains overridable through deployment
configuration.

General application encryption uses a versioned symmetric keyring for manual
Family codes and other reversible values intentionally stored in PostgreSQL;
integration secret values remain in credential files. Every ciphertext envelope
records its algorithm/version and key ID; exactly one key is active, and only
it writes, while a `decrypt-only` key may still decrypt. The signing keyring
likewise signs with its one active key, and a `verify-only` key only verifies.
The encryption step itself is ParishKit's shared `parishkit.aead`
([secrets and filesystem helpers](../../intro/spec.md#secrets-and-filesystem-helpers)).

Reusable email-link tokens and credential-bearing mail substitutions use a
separate versioned public/private sealed-box keyring from a maintained
cryptographic library. Ciphertexts carry format version and recipient key ID.
`web`, `worker` and `scheduler` receive only the public encryption keyring;
`web` and `worker` may generate and seal a new random token, but none of the
three can recover any retained plaintext.
Only `mail-dispatch` may decrypt with the private decryption-key ring, as the
planned [`token-key-rotation`](#replacing-a-stored-key) profile will. Only
three others may read it: the `backup-worker` profile, only to seal it into
each backup set ([runtime storage](../operations/spec.md#runtime-storage));
the ring's own credential installer, which holds that directory writable; and
the [offline bootstrap profile](../operations/spec.md#offline-bootstrap-profile),
which creates it. No other service may receive it. This keyring is
independent of the general application and Family-code MAC keyrings.

Family-code lookup uses a distinct versioned MAC keyring. Every fingerprint row
records its MAC algorithm/version and key ID; one key is active for new rows and
older keys may be lookup-only. A lookup computes the
domain-separated HMAC of the canonical candidate under every accepted key and
matches any corresponding row.

Key usage distinguishes `active` (new fingerprints and authentication),
`lookup-only` (authentication only), and `collision-only`
(never authentication). Nothing needs a collision-only key any more: the
rehearsal reservations that did are
[retired](#retired-rehearsal-credentials).

Bulk code generation runs inside its surrounding atomic `READ COMMITTED`
population/promotion transaction. It locks the campaign's code-generation row,
holds the accepted MAC-key set stable (the shared key-set lock), and
generates bounded candidate batches in memory. One set-based query rejects
any candidate whose digest under any accepted key already exists and bulk-inserts every fingerprint
row for the remaining candidates. The unique `(campaign, key ID, digest)`
indexes remain a final safety constraint. A batch-level savepoint/retry handles
an unexpected constraint race; the number of subtransactions is bounded by
retry rounds, never Families, and accepted existing codes never change. This
also prevents duplication of a code indexed only under an older accepted key.

Public code lookup iterates only active/lookup-only keys. A collision-only
key kept from before the [#205 upgrade](#real-credential-lifecycle) stays in
the operational keyring until a key can be retired (below); its copies in
backup sets age out with the sets that need it
([runtime storage](../operations/spec.md#runtime-storage)).

### Replacing a stored key

No command, page or profile replaces a site's stored keys yet
([#3711](https://github.com/epiphany40223/parishkit/issues/3711)): the
general-encryption, email-link token, Family-code MAC and signing keyrings
stay as initial provisioning made them. Changing a keyring file by hand is
no way round it: the database records which keys each ring holds, and the
work that uses the general, MAC or token ring (such as sign-in by
Family code, population and mail) refuses one that does not match the record
(`key_set_lock`). No such check covers the signing ring.

The building blocks exist and are tested (`campaigns/credential_keys.py`,
`key_retirement.py`, `cipher_rotation.py` and `mac_rotation.py`), but
nothing in the product calls them. A future command must keep these rules:

- **Adding.** The new key is validated and given to every service that needs
  it, `mail-dispatch` included for a link-token key, before it becomes the
  active one; every earlier key and its material stays in the ring.
- **Migrating.** Retained ciphertext is re-encrypted, and every retained
  Family code gets a fingerprint under the new MAC key, in batches that are
  each one transaction and can be repeated. A failure leaves every key
  usable and the migration retryable. Link tokens are re-encrypted only
  inside `token-key-rotation`, since only it and `mail-dispatch` may read
  the private keys.
- **Retiring.** Only an inactive key may go, once every service has stopped
  issuing under it, a complete check of the retained ciphertext finds none
  that needs it, and no message still holds a value sealed to it (one whose
  delivery is uncertain counts); and, for a MAC key, once every retained
  code has a fingerprint under the active key and the old key is
  `collision-only`. Every retained backup that needs the key must keep a
  copy of it, or be re-encrypted first.
- **Signing.** A replaced signing key stays `verify-only` for the longest
  lifetime of the credentials issued under it, and goes once audit confirms
  that window has ended.

## Identity and session security

Staff entering a response for a Family sign in to the Family form through
the [Open form](../reports/spec.md#open-form) hand-off at
`/family/assisted`, never with an Admin session in the Family namespace.

Administration authentication uses Google through django-allauth with OAuth
authorization code flow, state, nonce, and PKCE. Only a Google-verified email is
accepted. The stable Google `sub` identifies the external account; normalized
email is re-evaluated against the current Admin portal users on every login
and privileged request. Google's identity token must carry Google's RS256
signature, this site's client as its audience, Google as its issuer and the
sign-in's own nonce. Its times (`iat`, `exp`, and `nbf` if present) may differ
from the server's clock by up to 60 seconds, as in Sync
([#4066](https://github.com/epiphany40223/parishkit/issues/4066)): the library
allows no difference, so that a clock one second slow refused everybody. Password, recovery, signup, and non-Google authentication endpoints
are disabled. The only exception is the
[local test sign-in](../local-environment/spec.md#local-test-sign-in), which
exists only in the LOCAL deployment profile. An
[automation session](../admin-automation/spec.md#automation-sessions) is not
an authentication exception: an Administrator approves it from a live Admin
session, and it then acts as that Administrator, including for
[privileged actions](../admin-automation/spec.md#fresh-gated-actions-from-the-command-line),
until it expires (at most 30 days) or is revoked.

If an external account rename/deactivation leaves no usable Admin login, an
authorized host operator may use the separate
[offline Admin-access recovery workflow](../operations/spec.md#offline-admin-access-recovery).
It repairs an Administrator user through the configuration authority; it does
not authenticate anyone, migrate a Google `sub` binding, or add a web recovery
endpoint. The replacement account must complete ordinary Google login and
current-user authorization. First-time bootstrap is not a recovery mechanism.

A user matches the verified normalized email exactly. Authorization is by
email address only (#952): there are no hosted-domain rules, and the signed
Google ID-token `hd` claim, an OAuth request hint, an email suffix, DNS/MX
records and client-supplied values never grant a role.

Administration OAuth endpoints use shared Valkey sliding-window counters after
resolving the source address through the configured trusted-proxy policy. The
default application limits are:

- 100 OAuth initiations per source IP per 10 minutes, so that a room of Ministry
  leaders on the parish's own network, who share one address, can sign in
  together ([#4011](https://github.com/epiphany40223/parishkit/issues/4011)). An
  initiation proves nothing and gives nobody access;
- 10 failed/invalid callbacks per source IP per 10 minutes; and
- 5 signed-but-denied callbacks per 15 minutes for each keyed Google `sub`/email
  fingerprint.

A signed-but-denied callback, one whose account Google verified and policy
refused, or whose account is over its own limit, doesn't count toward its
address's ten ([#4017](https://github.com/epiphany40223/parishkit/issues/4017)).
Otherwise ten leaders in one room who first choose a private Google account
would lock everybody there out. An invalid or failed callback for which Google
has verified no account does count (one cancelled at Google is no failure, and
one that failed at Google is told apart below), and
an address that reached its ten gets no callback through, whoever sends it. A
callback reaches Google only with the one-use state of an initiation, so each
account tried uses up one initiation, counted at the address that made it. The
deployment-wide detector counts signed-but-denied callbacks too.

A callback refused only for the time in its token counts nowhere
([#4066](https://github.com/epiphany40223/parishkit/issues/4066)): neither
toward its address's ten nor in the detector. The server's clock is at fault,
and with it off every sign-in is refused, so ten tries would lock the network
out as well. This opens no way to guess: the signature is checked before the
times, so only a token that Google signed gets there, and each try used up one
counted initiation. It leaves the anonymous `admin_login_denied` sample and one
WARNING in the process log, `sign_in_refused_for_clock`
([categories](../../../guides/stewardship-operational-alerts.md#process-log-warning-categories)).

A callback that fails at Google counts nowhere either
([#4105](https://github.com/epiphany40223/parishkit/issues/4105)); otherwise ten
tries while Google is away would lock out a room of Ministry leaders. What
counts is decided by whose fault the failure can be:

| The callback | Whose fault it can be | Counts |
| --- | --- | --- |
| An unknown or used state, but for the kinds below | The visitor's | Yes |
| An `error` in its address, but for a cancelled sign-in | Anybody can write it there | Yes |
| Google answers its code with a 4xx other than 429, readable or not | The visitor's: Google refuses a made-up or used code with a 400. (A wrong client secret of this site's gives a 4xx too, but then nobody can sign in.) | Yes |
| Google's token has no identity token, one that doesn't fit this sign-in, or one whose key isn't among Google's certificates | The visitor's, who can change what Google is asked | Yes |
| Google's token or certificate address doesn't answer, or answers with a 429, a 5xx, or a 200 that isn't a JSON object | Google's or the network's between | No |
| Google's certificate address answers with any other 4xx | Google's: nothing of the visitor's is sent there | No |
| Too many other sign-ins are waiting for Google | Google's, which is slow or doesn't answer | No |

The last three open no way to guess: Google judged no code, and each try used up
the one-use state of one counted initiation. They leave the anonymous
`admin_login_denied` sample and one WARNING in the process log,
`sign_in_failed_at_google`, and the page reads "Sign-in didn't finish".

A sign-in asks Google from within its web request, on a thread that Families
need too. So at most four requests to Google run at a time in one web process,
and never on more than half of its threads
([#4109](https://github.com/epiphany40223/parishkit/issues/4109)). A sign-in
waits up to two seconds for its turn, in order of arrival. With the default 8
threads in each process that is enough for a room of leaders while Google
answers normally. A sign-in that gets no turn ends as the last row says; each
web process logs at most one of those a minute. So while Google hangs, at least
half of the threads are held by sign-ins for no more than those two seconds
each.

Somebody who goes Back to Google's list of accounts and chooses again sends a
state that is already used up
([#4021](https://github.com/epiphany40223/parishkit/issues/4021)). Such a
callback never reaches Google. Nor does one whose state waited there longer than
the ten minutes it is good for
([#4025](https://github.com/epiphany40223/parishkit/issues/4025)). While the
address is under its ten, three kinds count only in the token bucket below:

- A browser with a live Admin session goes to the Admin home, whatever unknown
  or used state it sends, also when the person's roles or Ministries have
  changed. The callback doesn't replace, renew or extend that session, and the
  redirect takes nothing from the request
  ([SEC-R-002](../../security/spec.md#return-addresses)). Its address has one
  fixed query, with which the page
  [says once whose session it is](../admin-portal/spec.md#login-and-denial-behavior)
  ([#4024](https://github.com/epiphany40223/parishkit/issues/4024)); it names
  nobody and grants nothing. The Admin home, once opened, counts as activity,
  as it does from any link.
- A browser with no live session, whose own session used up that very state
  last, reads "Sign-in didn't finish". Its first use was judged for what it
  was.
- A browser whose own session still holds the state, which is too old, reads
  the same, signed in or not. The session is kept on the server and opened by
  the browser's cookie alone, so it proves that this browser started that
  sign-in. The state is then used up. Each such state took a counted
  initiation; repeats are held by the token bucket, reach no provider and say
  nothing new. It works for as long as the session holds the state: with nobody
  signed in until 15 minutes after the last initiation, and until another
  initiation clears it. Later, the callback counts.

Any other unknown, used or too old state counts as an invalid callback, as does
any callback from an address that has reached its ten.

Exceeding a limit returns the safe "Too many sign-in attempts" denial
response with `429` and a progressive `Retry-After`, capped at one hour; the
page says to wait the whole window, ten minutes, or fifteen once Google has
verified the account, whatever the `Retry-After`. The other Admin sign-in refusals say which kind
they are, and only the "No access with this account" page names an address,
the one Google verified on that callback
([login and denial behavior](../admin-portal/spec.md#login-and-denial-behavior)). No identity receives a permanent
or global account lock; a successful authorized login clears only its identity
failure counter. Adding a user or raising a user's role atomically increments a
denial-counter namespace version, invalidating existing identity-denial counters
so a newly authorized user is not held by earlier denials; it audits the reset
without clearing per-IP abuse counters. Counter keys and logs never store raw
callback tokens or an email solely for throttling. Deployment YAML may tune
thresholds, but production startup warns about values weaker than the defaults.
The initiation limit may also be changed on an installed site: unlike the other
thresholds, it is not a provisioning input that an update holds to its first
value. A site whose YAML names it keeps its own number.

Every per-source limit and source count in this specification (the token
buckets, the per-IP and IP/code-pair windows, and the distinct-source counts of
the deployment-wide detectors) keys on the source's network, not its exact
address: an IPv4 address as is, an IPv6 address by its /64 prefix, and an
IPv4-mapped IPv6 address (`::ffff:192.0.2.1`) as the IPv4 address it names. One
IPv6 end site normally holds a whole /64, so keying each address separately
would give one attacker a new budget per address. Hosts sharing a /64, like
hosts behind one IPv4 NAT, share its budget. The resolved client address itself
stays exact everywhere else.

Early Django middleware applies a coarse token bucket to `/admin/login` and the
OAuth callback after trusted-client-address resolution but before OAuth
state/session allocation or django-allauth handling: 60 requests per source IP
per minute with a burst of 20, returning `429` for excess traffic, whose page
for a wait of a few seconds
[says so](../admin-portal/spec.md#login-and-denial-behavior). A callback that
only this bucket refuses was never looked at, so it is not a failed callback: it
doesn't count toward its address's ten, or leaders who press together would
lock their own network out
([#4011](https://github.com/epiphany40223/parishkit/issues/4011)). It counts in
the deployment-wide detector alone. The more specific sliding-window limits
above still run for admitted requests. The application additionally detects 100
failed, denied or refused Admin callbacks across at least 10 source IPs or
identity fingerprints within five minutes. Crossing that
deployment-wide threshold emits one deduplicated WARNING/Admin notification and
increases progressive backoff; sustained abuse for three windows becomes
CRITICAL.

Today a WARNING notifies nobody: the application records one WARNING incident
per five-minute window, with its audit event, and only CRITICAL sends
Administrators a notice. Who hears of a first burst awaits the Administrator's
decision ([#3760](https://github.com/epiphany40223/parishkit/issues/3760)).
The increased backoff doubles the `Retry-After`, still at most one hour, of a
failed or denied callback that reaches a limit; a callback already over a
limit gets the ordinary value.

Local and production deployments exercise the identical application limits. The
proxy's non-participation in authentication limiting is owned by the
[production ingress specification](../operations/spec.md#production-ingress-and-tls).

The deployment-wide counter includes callback attempts rejected by the token
bucket or by either specific sliding-window limiter. A request rejected by a
pre-verification IP limiter contributes only its keyed, short-lived source-address fingerprint and
does not allocate OAuth state, parse or retain a raw token, call Google, or
reach django-allauth. The keyed-identity limiter necessarily runs only after
provider exchange and signed identity verification; its rejection contributes
the safe identity and source-address fingerprints but retains no raw callback/
provider token. Either path increments telemetry despite its ordinary `429`,
and one request contributes only once to the aggregate counter.

Early middleware also applies a coarse token bucket to every
`/access/<token>` exchange, before token digest computation or database lookup:
120 requests per trusted source IP per minute with a burst of 30. Valid and
invalid tokens consume the same bucket and excess requests receive a generic
`429` with bounded `Retry-After`, whose page for a wait of a few seconds
[says so](../parishioner-portal/spec.md#availability-and-entry); limiter keys
and telemetry contain only a short-lived keyed source-address fingerprint,
never the path or token. Valkey is authoritative during normal operation. If
Valkey is unavailable, each web process immediately uses an equivalent bounded
in-memory bucket so secure links remain available with a per-process rather
than deployment-wide ceiling. The fallback resets on process restart, does not
weaken the separate readiness/CRITICAL signal, and returns to Valkey
automatically when it recovers.

Public authentication failures use bounded, sampled durable audit signals: at
most one event per deployment per five minutes independently for invalid secure
Family links, failed manual Family codes, and denied Admin logins. PostgreSQL
time and cross-process exclusion enforce this bound, including during Valkey
outages. Samples contain the rejection class/outcome, not attempted values,
token paths, source addresses, or source/candidate/token fingerprints. They are
not an exact attempt count or a replayable history of failed authentication.
An Admin sign-in by a Google account that Google has verified and policy then
refuses is instead recorded as `admin_login_refused`, naming that account as
its actor, at most once per account and at most 20 times per deployment
every ten minutes; Google accounts are cheap to create, so past that ceiling
such a refusal falls back to the anonymous sample
([sign-in activity](../admin-portal/spec.md#sign-in-activity)).
Per-attempt accounting for distributed-abuse detection remains in the
short-lived keyed telemetry described above when its backing store is available;
sampling never substitutes for that accounting. Every successful login remains
individually audited with its session and actor attribution, without credentials.

Admin sessions have a 60-minute idle timeout and 12-hour absolute lifetime.
Family sessions have a 60-minute idle timeout and four-hour absolute lifetime.
Both receive a visible warning before idle expiry. On every Admin page,
including the initial-setup wizard, one shared modal dialog opens five minutes
before the session's nearer deadline with a live countdown. Its **Stay signed
in** button is a CSRF-protected POST that counts as Admin activity and renews
only the idle deadline (and therefore the setup attempt's, which follows the
same session); it never extends the absolute lifetime, so when that limit is
the nearer one the dialog says so and offers only signing in again. Before
warning, when the tab becomes visible again, and periodically while the dialog
is open, the page re-reads the deadlines from a passive status endpoint that
renews nothing, so activity in another tab dismisses the warning. When the
deadline passes the dialog reports that the Admin was signed out and links to
sign-in. A status read that finds the session already ended (signed out in
another tab, revoked, or the Admin's access removed) ends the countdown at once
and shows the same dialog without blaming inactivity. A changed role is not an
ended session: the status read still reports the deadlines, and the next page
the Admin opens applies the new role. A failed status read (a server error or
no connection) keeps the countdown going. One without an answer holds the
warning back for 10 seconds at most and never stops the countdown. Its late
answer still counts, so the warning closes when another tab turns out to have
kept the session alive; coming back to the tab sends a new one while an old one
hangs. Past the deadline the page says "signed out" only once the server
confirms it, or a read sent since then fails while no Stay signed in waits for
its answer, never because an answer is missing
([#3785](https://github.com/epiphany40223/parishkit/issues/3785)). When Stay
signed in has no answer after 30 seconds, the dialog says "The server has not
answered yet. Check your connection and try again." and the button can be
pressed again. The first request is never ended, because its answer can bring a
new session cookie, and whichever press is granted counts. A press that is
refused, or a status read that finds the session ended, says "signed out" only
when no press was granted since it was sent and none can still be answered:
the granted one may have replaced the session that the other was sent with
([#3991](https://github.com/epiphany40223/parishkit/issues/3991)).

While the dialog says "signed out", the page behind it is hidden
([#4061](https://github.com/epiphany40223/parishkit/issues/4061)): on a shared
computer the next person must not read what a tab left open still shows. Only
the dialog can be seen, printed, found with the browser's find or read by a
screen reader; open tips, menus, notices and other dialogs are hidden too, and
the tab's title is the dialog's. Nothing is removed and nothing moves. The
rules:

- **The same person** signs in again, in the new tab that the dialog's **Sign
  in again** opens or in any other: the page shows again as it was, with what
  was typed, and the parts that update themselves go on. Its forms take the
  CSRF token of each status answer, so saving works also when the page had not
  noticed the new sign-in.
- **Another person** is signed in: the page loads afresh, as a GET of its
  address. If it had not noticed the sign-out, it does so as soon as the
  server has answered; until then it still shows, since hiding it first would
  make every return to a tab flash. If the load has not come after 10 seconds,
  the page says "signed out".
- **A setup** belongs to its sign-in. On a setup page the dialog says that the
  page can't be used any more, and it loads afresh for anybody.
- **It can't tell** who is signed in: the page stays hidden.
- **Not the end of a session:** a server error, no connection, no answer, an
  update's restart or a computer that slept. The page is hidden only when it
  says "signed out", by the rules above. If that was because its deadline had
  passed and the server could not be asked, it shows again once the server
  says that the session goes on.

The status endpoint names whose session it is (the user's opaque ID, which the
page carries too) and gives that person's CSRF token. The page asks it when its tab
comes back into view and when the browser's Back restores the page; when its
window gets the focus or one of its own reads is refused (401 or 403), once and
at most every 30 seconds; and, while it is hidden but in view, every 30
seconds, when its other automatic reads rest. A refused read alone hides
nothing: it may be a changed role. A page without automatic reads, in view in a
second window that nobody clicks, notices a sign-out only near its deadline.
These reads are passive,
and a passive read never deletes or renews a cookie, so a slow one cannot undo
a new sign-in. Not chosen: emptying the page, as the Family form does, which
would lose what somebody typed when a session ends by itself.

No Admin action checks how long ago the session signed in with Google
([#1547](https://github.com/epiphany40223/parishkit/issues/1547)), and
none may in future: viewing or revealing a secret, credential, code or key
follows [SEC-R-001](../../security/spec.md#authentication). Google
ignores `max_age` and never returns `auth_time`, so such a check proved only
that the browser still held a live Google session, usually a one-click
pass-through; it did not stop someone at an unattended, unlocked computer, and
the session cookie it would guard against is already HttpOnly and Secure,
stored server-side only as a hash, and bounded by the idle and absolute
timeouts. Privileged operations such as Production transition, campaign
reopening, ParishSoft publication, secret replacement, exports, mail
pause and resume, Production withdrawal, maintenance closure, backup-key
changes and automation session approval are instead protected by the
server-side role and permission checks, CSRF protection, the session timeouts,
their preview and explicit confirmation, and their audit event. Their SQL
guards still bind each effect to a live, unrevoked, non-idle session of the
acting Admin and record that session's verified Google sign-in instant as
audit evidence, but they no longer check its age. The login asks Google for
account selection (`prompt=select_account`) and nothing else; every
successful sign-in issues a new session and opens the Admin home page, or
the Admin page whose load found the session ended
([ended sessions](../admin-portal/spec.md#login-and-denial-behavior)).

Passive presence heartbeat and ordinary background polling never refresh idle
expiry. The first-Admin wizard's staged-source-load progress page, which could
renew the bootstrap Admin's idle deadline, was removed with the setup load
([#2233](https://github.com/epiphany40223/parishkit/issues/2233)): no
wizard task, tab, Admin session, or ordinary background request renews idle
expiry, and none extends the two-hour setup watchdog or 12-hour session
lifetime.

While a Family form is visible, the conforming client schedules a CSRF-protected
activity keepalive after keyboard, input, pointer, or touch interaction, or a
person's click that comes without one, as an assistive program may press a button
([#4229](https://github.com/epiphany40223/parishkit/issues/4229)), at most
once every five minutes. A script's own click never counts, one press counts once,
and none is sent beside a sign-out, which checks the session itself. Two exceptions keep a Family who is still working
signed in: the session-ending warning's Stay signed in button sends one at
once ([#3086](https://github.com/epiphany40223/parishkit/issues/3086)), and
one that fails with ten minutes or less left is followed by another about 30
seconds later, unless the four-hour limit is what ends the session, since the
server paces only successful renewals. No answer in 30 seconds counts as a
failure, so the next then goes out about a minute after it was sent, with at
most four out at once; but a late answer still moves the deadline, never to an
earlier time ([#3785](https://github.com/epiphany40223/parishkit/issues/3785)).
Merely focusing a tab, receiving a timer event, or
leaving it visible does not cause the supplied client to send one. The server
does not treat the client's activity claim as trustworthy or attempt to prove a
human interaction: any correctly authenticated, CSRF-valid keepalive within the
rate limit may refresh the 60-minute idle deadline. The request contains no
answers or field identifiers, returns the authoritative deadline, and never
extends the four-hour absolute lifetime. The idle-warning UI uses the returned
deadline and remains keyboard and screen-reader operable.

Authorization changes take effect on the next request and invalidate sessions
that no longer have any role. A change of roles or Ministries also replaces the
Admin session, at the next request a person makes. The few views that admit
even such a request read-only (the live date list, for example) refuse it until
another request has replaced the session. An automatic read (a GET marked
`X-ParishKit-Read: passive`,
[passive reads](../ui-conventions/spec.md#pages-that-update-themselves)) is
held to the new roles and Ministries, or refused, but sends no new session
cookie: the page may end it before its answer arrives, and a new cookie lost
with it would sign the Admin out
([#3991](https://github.com/epiphany40223/parishkit/issues/3991)). The mark is
the client's own word, so it only ever leaves the session as it was. A read
that renews activity replaces it whatever it is marked. A POST is never admitted
on the old session: it replaces it or, where its view only reads, is refused.
Both time limits stay as they are, and a session with no role left ends at once.
Removing or demoting the last Administrator user, or the bootstrap Administrator before another Admin exists, is
prohibited. An immediate Administrator grant creates the durable dashboard
security event and preexisting-Administrator operational notifications defined
by the Admin portal
([user change checks and alerts](../admin-portal/spec.md#user-change-checks-and-alerts)).
Notification delivery is not part of the activation
transaction and cannot erase or delay its audit evidence.

The role-change policy (no extra confirmation step) is an explicit accepted product risk
favoring low-friction role maintenance. Its controls are detective, not
preventive: a compromised Admin session can create persistent
access before notification is acted upon. The durable event and preexisting-
Admin notification for Administrator grants, CSRF/current-role checks,
complete audit, and last-Admin guard are the selected compensating controls;
implementations must not imply they prevent a misused live session from
granting access.

Cookies are `Secure` in production, `HttpOnly`, `SameSite=Lax`, narrowly
scoped, and rotated at login/privilege transition (above). Family and
administration sessions are separate namespaces; acquiring one never grants the other. Each
namespace has its own session and CSRF cookies (`pk_family` and
`pk_family_csrf` on `/`, `pk_admin` and `pk_admin_csrf` on `/admin/`), so a
sign-in or CSRF rotation in one never invalidates the other's open pages (see
the [CSRF namespaces guide](../../../guides/stewardship-csrf-namespaces.md)).

The `pk_family` cookie is sent without an end time (no `Max-Age` or
`Expires`), so it goes when the browser closes and the next person at a shared
computer doesn't open the last household's form
([#3737](https://github.com/epiphany40223/parishkit/issues/3737)). The
server's idle and absolute limits above hold whatever the browser does: some
browsers bring such cookies back with their tabs. A Family that closed its
browser signs in again with the same code or link. The `pk_admin` cookie
carries the session's end. The CSRF cookies keep their own age: they sign
nobody in.

The database never holds a usable Admin session key
([#995](https://github.com/epiphany40223/parishkit/issues/995)). The `pk_admin`
cookie carries the key, but the Admin session store keeps the Django session
and its Admin session record only under a digest of it (the first 40
hexadecimal digits of its SHA-256), and digests every presented key before
looking it up. A stored value read from the database or a backup is therefore
useless as a cookie, and a SQL check that is handed a session key compares
its digest (`stewardship_admin_session_key_v1`) with the stored one, so a
stored value fails there too. An insert guard refuses an Admin session record
under an undigested key. Session keys are long random values, so an unkeyed
digest cannot be reversed by search and SQL needs no secret to compute it.
The upgrade that introduced this ended every Admin session stored before it,
recording `admin_revoked`; Administrators signed in again. Family sessions are
unchanged and keep Django's own storage.

## Family credential security

[Open form](../reports/spec.md#open-form)'s hand-off at
`/family/assisted` signs in with the Family's code below, through its own
SQL sign-in that also proves the Admin's live session and admits a closed
campaign ([Open form after the campaign
closes](../reports/spec.md#open-form-after-the-campaign-closes)); it
creates, replaces and cancels no code or link.

Each participating Family receives one Production eight-character code per
campaign. Code
generation uses `ABCDEFGHJKMNPQRSTUVWXYZ`, excluding visually confusable
`I`, `L`, and `O`. Codes are case-insensitive, collision checked, stable for
the campaign, and never recycled within it. A reactivated Family regains its
original code.

Testing uses each Family's real code and link, as
[Real Family credentials in Testing](#real-family-credentials-in-testing)
specifies. Previews and test sends that are not for a real Family in Testing
use clearly labelled non-authenticating placeholders. A code with a leading
`I` or a link token with the `test.` discriminator was a Testing-only
credential before #205; none is issued or accepted in either mode.

Go-live gate acquisition invalidates the rehearsal epoch and all its Family
sessions before cleanup begins. Every Family request checks its session's mode
and epoch; an existing Testing session cannot become a Production session.
Cleanup destroys sealed message substitutions. A
cancelled transition, pre-start withdrawal, or later Testing return creates a
fresh epoch lazily when rehearsal next begins.
Final Production activation requires the prior epoch to remain invalidated.
Family codes and
token generations are not replaced by this cleanup, and
no go-live step replaces, rotates or discards a code or link: the
Testing draft's links are made before go-live
([real credential lifecycle](#real-credential-lifecycle)). Storage follows the
[data model](../data/spec.md#family-campaign-identity).

The manual code is a low-sensitivity, campaign-scoped access mechanism rather
than a high-security credential. It is unusable while the campaign is closed,
but the same code becomes usable again if that campaign is formally reopened.
It never grants access to another campaign, and a successor campaign issues a
new code, limiting disclosure to one Family in one campaign. It remains
encrypted at the application layer to avoid accidental exposure from raw
storage, while authorized Admin/Staff report and export services may decrypt it
in bulk. Versioned HMAC fingerprint rows support unique lookup without
decryption scans. Email links contain an independent 256-bit random token. The
reusable token is stored in a versioned sealed-box ciphertext
envelope alongside an unkeyed SHA-256 lookup digest over a domain-separation
prefix, the campaign's identity and the token bytes; its entropy makes a
rotatable lookup MAC unnecessary. Incoming exchange uses only the digest.
Only `mail-dispatch` (and the planned
[`token-key-rotation`](#replacing-a-stored-key)) may decrypt the token
ciphertext; Admin pages, reports, exports, logs, and general workers cannot.
`mail-dispatch` has no read grant on the ciphertext columns: a database
function gives it one message's own token only while it holds that unsent
message's delivery task under a live lease, so it cannot read every Family's
token at once.

Tokens are campaign-bound, reusable until invalidated, and rejected whenever
the campaign is closed or the Family is ineligible. Nothing replaces one
Family's token, because Production codes and links stay valid for the rest of
the campaign (see the
[bulk Family send's constraints](../background-processing/spec.md#bulk-send-work-outside-the-lock)).
Campaign close destroys recoverable token ciphertext
and digest while retaining non-secret generation/revocation audit metadata; a
later guarded reopen prepares a new inactive token generation asynchronously
and selects it only at final confirmation, before new Family mail can be sent.
All Production token lookup and dispatch checks use the Campaign's active generation
pointer as defined by the [data model](../data/spec.md#family-campaign-identity).
Temporary Family ineligibility does not destroy the ciphertext, so reactivation
during the same open campaign can restore the existing link.

Restore is not an exception: it keeps the restored codes, links, token
generations and credential epoch, and its release activates nothing new (the
Administrator's hard rule; see the
[restore workflow](../admin-portal/spec.md#restore-release)).

Stored uniqueness and submitted lookup use one canonical value: remove ASCII
spaces and hyphens, convert ASCII letters to uppercase, and require exactly
eight ASCII `A`-`Z` letters. The HMAC input is that validated canonical value.
Submitted `I`, `L`, and `O` are valid lookup candidates even though code
generation never emits them: in both modes these candidates follow the same
constant-behavior not-found path as any other nonmatching candidate. Case and
friendly delimiters cannot create distinct credentials.

Access-token routes never log token path segments. Successful exchange rotates
the session, redirects to a clean URL, and emits `Referrer-Policy: no-referrer`.
Hosted files under `/files/` send `no-referrer` too, since a document may link
to another site.
Every other response from the application uses `Referrer-Policy: same-origin`:
nothing is sent to another site, and browsers keep sending the real `Origin`
with same-site form POSTs, which the CSRF check requires (under `no-referrer`
they send `Origin: null`).
The security middleware also sends `X-Robots-Tag: noindex, nofollow` on every
answer of the application, errors and files included, except at `/`, `/about/`,
`/privacy/` and `/terms/`
([#4404](https://github.com/epiphany40223/parishkit/issues/4404)). It asks search
engines not to keep the Admin sign-in page, or a file's or a refused personal
link that somebody posts in public. A valid personal link sends an engine, which
keeps no cookies, on to `/`; whether engines obey the header on those redirects
isn't known. So the page at `/` also names its own address in a
`<link rel="canonical">`, built from the deployment's public address and never
from the request: an engine is told to list that address, not the link it came
by. There is no `robots.txt` that forbids addresses: an engine that may not read
a page can't see its `noindex`. What Caddy answers by itself has no such header
and needs none: its redirect from http to https leads to an answer that has it
where it is due; its maintenance page (503), its page for a body that is too
large (413) and its 404 for internal routes are errors; and the static files are
the application's own stylesheets, scripts and icons, with no parish's data.
Family pages and responses use `Cache-Control: no-store`.
The security middleware sets `Cache-Control: no-store` on every response
except static assets and two public, anonymous byte routes whose views choose
their own caching: [hosted files](../hosted-files/spec.md) under `/files/`
(`no-cache` with an ETag) and retained branding images under `/branding/`
(`public, max-age=31536000, immutable`, since each image URL names one
immutable asset). It keeps a view's own caching only for a marked `200` or
`304` response on those paths that neither sets nor varies on cookies, so a
private, authenticated or error response is never made cacheable by mistake.
Every administration report response containing Family PII, Family codes,
financial data, or census data uses the same no-store policy.
Exact-code search values are accepted only in a CSRF-protected POST request
body, never a URL/query string, and are omitted from application/proxy request
logs. Code-bearing exports use the ordinary authenticated temporary-export
controls
and complete report/export audit defined by the
[Campaign Family directory](../reports/spec.md#campaign-family-directory). Codes remain absent
from application logs, operational notifications, and unprivileged reports.

Failed Family-code attempts use Valkey sliding-window limits keyed by source IP
and by source-IP/code-fingerprint pair, where "source IP" is the source network
defined under [identity and session security](#identity-and-session-security).
Defaults are five failures per pair per 15 minutes and 100 failures per IP per
10 minutes, followed by `429` responses with increasing retry intervals. There is no limiter or lock keyed only by a
code fingerprint: failures from one or more other source addresses cannot
disable a valid Family credential. A successful request remains usable unless
its own source IP is limited and clears only that IP/code-pair failure counter.
Every unsuccessful eight-letter candidate, including one containing `I`, `L`,
or `O`, consumes both applicable failure counters. A server request with the
wrong length or nonletter input consumes the per-IP counter but has no
code-fingerprint counter. Ordinary browser validation rejects that format
before submission: the sign-in page's code field has a `pattern` that takes
exactly what the server takes, eight ASCII letters in either case with ASCII
spaces and hyphens anywhere, so it needs no script and says nothing about
whether a code exists
([#4048](https://github.com/epiphany40223/parishkit/issues/4048)).

The larger per-IP allowance accommodates different Families sharing parish
Wi-Fi or another network egress address. Those Families still share the IP
budget, and reaching it limits valid requests from that address until the
window permits them again, on a page that
[says so](../parishioner-portal/spec.md#availability-and-entry). The smaller
pair limit constrains repeated attempts against one candidate without
consuming the entire shared-network allowance after only a few mistakes. Both
defaults remain deployment-configurable.

The application also detects a distributed guessing burst when at least 100
invalid attempts across at least 20 source IPs occur within five minutes.
Distinct candidate-fingerprint count is diagnostic information only, never a
prerequisite for detection; repeated guesses from a small dictionary count
toward the same attempt threshold. Crossing that deployment-wide
threshold emits one deduplicated WARNING/Admin notification, temporarily
halves the per-IP limit (from 100 to 50 by default), and adds progressive delay
to unsuccessful responses. Valid codes continue to succeed, except from an
address over that halved limit; emailed links are not affected. Abuse sustained
for three consecutive windows becomes CRITICAL. Recovery expires the elevated
controls automatically and may send one resolved notification. Thresholds are
deployment-configurable, but production startup warns about values weaker than
these defaults. Counter keys, logs, and notifications never contain plaintext
codes. Error messages and timing do not distinguish unknown, inactive, or
non-Parishioner codes.

Two of these are not built. As for Admin sign-in, a WARNING today records one
incident per five-minute window, with its audit event, and only CRITICAL
notifies Administrators
([#3760](https://github.com/epiphany40223/parishkit/issues/3760)). Unsuccessful
responses get no added delay, which the pre-launch gate lists among its
[known limitations](../../../guides/stewardship-prelaunch-gate.md#known-limitations-for-the-humans-approval).

Attempts rejected by either Family-code sliding-window limiter still contribute
exactly once to the deployment-wide detector, using only the same keyed,
short-lived source-address and candidate fingerprints. Rejection never prevents
aggregate WARNING/CRITICAL detection or causes a plaintext candidate to be
retained.

Valkey limiter storage is required for public routes that accept guessable
credentials. If it is unavailable, the Admin login page, Admin OAuth
initiation/callback and manual Family-code submission fail closed before
credential evaluation with a temporary-unavailability response and bounded
`Retry-After`; a typed Family code's page has
[its own words](../parishioner-portal/spec.md#availability-and-entry). Existing
authenticated sessions, authorized Admin/Staff Family-code reports/search, and
`/access/<token>` exchange remain available because they do not expose a public
guessing oracle; token exchange uses the bounded per-process anti-flood fallback
above. The same holds for a web server that starts, or replaces one of its
processes, while Valkey cannot be reached: it records the outage and serves the
rest. Such a process opens the closed routes by itself, after its first accepted
health check of the limiter store, which it tries about every 5 seconds, whether
or not requests come. A Valkey that answers, but refuses the password or a
command, still stops the start; so does a wrong key or setting that shows
without Valkey. Only the web server's own start goes on so: a command that
confirms a credential still needs Valkey.
Limiter-store unavailability makes readiness unhealthy and creates one
deduplicated durable CRITICAL event; notification delivery resumes from
PostgreSQL-backed work when workers can run.

Rate-limit windows are intentionally ephemeral. A Valkey restart or eviction may
start affected windows empty; the application records that loss but does not
reconstruct counters from security logs. This accepted reset never permits
serving a guessable-credential route while the limiter store itself is
unavailable.

Authentication recovery notifications require observed evidence. Abuse and
counter-loss episodes resolve after five minutes of healthy observations, with
no observation gap greater than 90 seconds. Each observation verifies actual
store continuity and reads current aggregate counts without adding attempts or
extending counter lifetimes. Missing evidence, a new failure, counter loss or
a longer gap resets the window; elapsed silence alone cannot resolve an episode.
Store-unavailability recovery still follows a successful real store operation.
Continuing unavailability updates a fixed-size recovery fence on each failure,
without creating per-request history rows. It adds at most one operational
episode observation per minute; notification repetition follows the independent
[suppression policy](../background-processing/spec.md#critical-errors-and-notification).

### Real Family credentials in Testing

> **Status:** built for
> [#205](https://github.com/epiphany40223/parishkit/issues/205)
> (Administrator decisions of 2026-12-02 and 2026-12-03, recorded on the
> issue: real Family codes work in Testing, there are no separate Testing
> codes, and the design stays simple), in two
> [code changes](#code-changes-for-real-testing-credentials).

Each Family has one code and one link per campaign, and they are the same in
Testing and in Production. The mode changes where Family mail goes and what
happens to the answers, never which credential a Family uses. Keeping Testing
data apart from live data rests on the session's mode and rehearsal, not on
a separate credential, under the
[Testing answer rules](#testing-answers-entered-with-real-credentials).

Family codes and links are private, but they are not high-value secrets. The
Administrators and Staff who test can already see and export every code from
the [Campaign Family directory](../reports/spec.md#campaign-family-directory),
and they have the same access once the campaign starts, so a real code or
link in a Testing email or on a Testing page is not an added exposure. The
design therefore keeps no record of which credentials Testing mail carried,
and no page, command or task replaces a code or link on request.

#### Real credential lifecycle

- **Codes** are unchanged: a Family's code is generated when it first
  becomes Portal-eligible, during the draft campaign's population or a later
  promotion ([data model](../data/spec.md#family-campaign-identity)), and it
  never changes during the campaign.
- **Links** are made while the campaign is a Testing draft, by the
  population owner, in the same transaction that records a current
  population ([data model](../data/spec.md#family-campaign-identity)).
  When reconciliation records a current Family population for the current
  campaign while global mode is Testing, the campaign is a `draft`, no
  restore review is pending and the campaign has no active link generation,
  it seals a new link for every Portal-eligible Family with the public token
  key and hands them to one `SECURITY DEFINER` SQL function, which creates
  the campaign's one generation, inserts the links, marks the generation
  ready against the population just recorded and makes it active. This
  happens whether or not a go-live is in progress, so a go-live's own
  refresh makes the links if the draft has none yet; making links never
  touches the go-live gate. Either the draft has a link for every
  Portal-eligible Family or it has none: there is no separate preparation
  task, staleness or discard. The step runs in a savepoint inside the
  population transaction: if it fails (for example, the worker's public
  token keyring no longer matches the recorded `token_public` key
  inventory, or no public token key is mounted), only the links roll back,
  the refresh commits, the failure is logged, and the next refresh that
  promotes tries again. From
  then on each promotion adds a link for each newly eligible Family in its
  own transaction, in Testing as it already does in Production, and a link
  that exists is never replaced.
- **Lock order.** Promotion runs under the work-order lock its caller
  holds and already takes, in order, the shared key-set try-lock (first, in
  `reconcile_families`; a busy key rotation fails the whole promotion
  before anything else, as today), the runtime row `FOR SHARE`, the
  deployment row `FOR SHARE`, the campaign row and the campaign's
  credential population `FOR UPDATE`, and its Family rows. The link step
  takes no new lock beyond the rows it creates (the generation and its
  links) and shared reads of rows already held; it never takes the runtime
  row `FOR UPDATE` and never goes through campaign controls, so it adds no
  lock upgrade. Because the key-set lock does not compare the
  `token_public` inventory, the link step itself checks that the public
  keyring it seals with matches the recorded inventory before it seals.
  Its pointer write raises
  the campaign's version, so an Admin review open at that moment (such as
  the Start go-live dialog) is refused once as stale and is simply opened
  again.
- **Go-live** replaces, rotates and discards no code or link, and creates
  links only when the draft has none yet, through its own refresh's
  population run as above. Start go-live still invalidates the rehearsal,
  which ends every Testing session, and cleanup deletes the Testing data;
  the codes and links go on.
  The Prepare step's link stage only checks that every campaign Family has
  its link ([go-live sequencing](../background-processing/spec.md#go-live-sequencing)),
  and Confirm Production activates the campaign with the generation that is
  already active. Confirm Production, not a change of active generation,
  releases the go-live gate, and Confirm Production's guard makes the
  Testing-cleanup checks that today's link activation makes.
- **Stop go-live, Cancel go-live and upgrades** keep every code and link.
  Cancel go-live still ends every session, and the campaign's return to
  Testing starts a fresh rehearsal, which scopes Testing data only. Going
  live again confirms the same generation.
- **Restore** writes no code or link, so it keeps every one the backup
  holds. A code or link made after the backup was taken is not in it: the
  next promotion gives that Family a new one, as today.
- **Close and reopen** are unchanged: close destroys the link tokens, and a
  reopen prepares a new generation as
  [reopen token preparation](../background-processing/spec.md#reopen-token-preparation)
  describes.
- **The upgrades that ship this.** The first refuses to run while a go-live
  is in progress (stop it first), so no go-live started under the old
  Prepare step is left waiting for its preparation. The scripted upgrade
  checks this in its step 1, before anything stops
  ([deployment runbook](../../../guides/stewardship-deployment-runbook.md#family-links-in-the-testing-draft-205)); the second
  refuses an open go-live too, because a cleanup already under way has
  counted the credentials it would delete. A draft campaign that
  exists then gets its links at the next refresh that promotes; the upgrade
  notes say to run a full ParishSoft refresh right after it (an unchanged
  quick update does not promote). The second stops accepting rehearsal
  codes (leading `I`) and `test.` links at once and drops their tables with
  their rows. Testing email already sent with them stops working; it
  reached only the Testing recipient. The current rehearsal stays, so
  Testing sessions already open and Testing answers already entered stay
  until go-live. Dispatch cancels and scrubs every Testing message in the
  `rehearsal` namespace that is still `pending` or `retry_wait` through its
  ordinary cancel path, and the migration refuses to run while any is
  `submitting` or `delivery_unknown`, so no
  message is left needing a credential that no longer exists; testers send
  again what they still need. A retry of an already failed one is refused.
  The scripted upgrade makes the same check in
  its step 1, again once the background services have stopped, and once
  more in step 2 once web has stopped (a go-live may have started during
  the backup); a refusal changes nothing and the previous release keeps
  running. The operator lets the workers settle or resolves those
  messages on Sent mail ("Not sure it arrived"), then runs the deploy
  again
  ([deployment runbook](../../../guides/stewardship-deployment-runbook.md#real-family-codes-and-links-in-testing-205)).
  An unattended nightly deploy that hits it fails the same way every night
  until someone does: waiting does not settle a "Not sure it arrived"
  email.

#### Testing use of real credentials

- **Sign-in.** In Testing, the Family portal accepts each Family's real code
  and link, at any time before the draft campaign's end and under every
  other admission rule, and opens a Testing session bound to the current
  rehearsal. A Testing session never becomes a Production session: the
  session carries its mode and rehearsal, and Start go-live ends it.
- **Before the campaign starts.** The start date does not hold Testing
  sign-in back ([#3143](https://github.com/epiphany40223/parishkit/issues/3143),
  Administrator decision 2026-12-12), so a parish can try the whole Family
  form, its receipt and a
  [chosen-Family test](../admin-portal/spec.md#production-transition) in the
  weeks before it. The draft's end still does: from then on Testing refuses
  as Production does. Production is unchanged: nobody signs in before its
  start. Python (`lifecycle.portal_admitted`) and the database each apply
  the rule, the latter in the rehearsal's initialization guard, both
  sign-in functions and the form's two write guards (frozen migration 0231).
  Only what someone asks for is sent early. Scheduled Testing mail goes out
  no sooner than without this rule: invitations, reminders and digests wait
  for the start, and a [report email](../report-emails/spec.md#one-time-sends)
  due before it waits too, although the rehearsal already exists.
- **The rehearsal.** The rehearsal (`RehearsalEpoch`) now scopes only
  Testing data: sessions, submissions, engagement rows, Testing occurrences,
  digests and exports. It is created as today, by the scheduler's empty
  rehearsal initialization (`ensure_preparation_epoch` in
  `jobs/family_mail_epochs.py`, admitted by the
  `family_mail_epoch_initialization` SQL guard): on a scheduler pass when
  global mode is Testing, the campaign is the current `draft`, its end has
  not passed, its population is clean and recorded at the current source
  generation, no go-live gate, restore review or campaign work gate is held
  and the campaign has no rehearsal, including after a Stop go-live or
  Cancel go-live. Testing sign-in and
  Testing mail wait until it exists.
- **Family mail.** Testing Family mail that carries credentials (scheduled
  invitations and reminders, and chosen-Family tests; submission receipts
  carry none) carries the Family's real code and link, sealed exactly as
  Production mail is, and goes only to the
  Testing recipient under [mode routing](../background-processing/spec.md#mode-routing).
  Preparing Testing mail writes no credential, so Testing preparation reads
  and seals as Production preparation does. While the draft has no active
  link generation (a link step that failed, or no promotion since the
  campaign was made), planning, preparation and chosen-Family tests wait
  for it rather than send mail without a link, and System health says so
  ([Why sends are waiting](../admin-portal/spec.md#why-sends-are-waiting)).
- **Test sends in Production.** While global mode is Production, a send to
  the Testing recipient (the readiness test, a test of unsaved text, report
  test sends) never carries a real Family's code or link; it keeps its
  clearly labelled non-authenticating placeholders.
- **Open form.** Staff [Open form](../reports/spec.md#open-form) works in
  Testing too, with the Family's code, and opens a Testing session whose
  form shows the Testing banner, so Staff see that what they enter is
  deleted at go-live. The hand-off records the mode it was made in and
  opens nothing in the other one.
- **After go-live.** A code or link in a Testing email opens that Family's
  live form, because it is the Family's real credential. Go live's Check
  step counts the delivered Testing emails that carry one and says to delete
  them, and the Start go-live dialog says what such a code or link opens
  ([Go live page](../admin-portal/spec.md#go-live-page)); nothing else marks
  Testing links.
- **Real Families before go-live.** A real Family that has its code before
  go-live (for example, from Staff) can sign in, weeks before the start too,
  into a Testing session whose answers go-live deletes; it then answers
  again in the live campaign. This is an accepted risk. The
  Testing banner says the answers are not kept, and the Campaign Family
  directory's Testing notice tells Staff not to hand out codes before
  go-live. Testing sign-in needs no Admin session.

#### Testing answers entered with real credentials

- A Testing session's answers are Testing submissions of the current
  rehearsal, whichever credential opened the session, under the
  [parishioner portal's Testing rules](../parishioner-portal/spec.md#testing-mode).
- Before go-live, Testing views, reports, exports and the Testing response
  funnel read only the current rehearsal, and Testing responded status
  (the "last submitted" banner, Testing reminder decisions) reads only its
  Testing submissions. Live submissions never count in Testing, and Testing
  submissions never count as live.
- Go-live deletes them with the rest of the Testing data, unchanged, after
  the [Testing responses](../admin-portal/spec.md#production-transition)
  list has named them. Afterwards a Family whose code was used in Testing
  has no response: it counts as not responded, receives its invitation and
  reminders normally, its form starts from ParishSoft data, it sees no
  "last submitted" banner, and no Production report includes its Testing
  answers.
- Keeping Testing answers past go-live is rejected: a tester's answers and a
  real Family's early answers cannot be told apart.

#### Retired rehearsal credentials

The design retires:

- Testing codes with a reserved leading `I`, `test.` link tokens and their
  issuance per rehearsal (`prepare_rehearsals` in
  `campaigns/rehearsals.py`);
- the `RehearsalCredential`, `RehearsalCodeFingerprint` and
  `RehearsalCodeReservation` records (tables
  `stewardship_rehearsal_credential`, `stewardship_rehearsal_code_mac` and
  `stewardship_rehearsal_reservation`), with their guards, their go-live
  cleanup categories and the collision-only MAC keys their reservations
  need (their copies in backup sets age out as
  [runtime storage](../operations/spec.md#runtime-storage) says);
- the Testing branches of Family lookup (`accounts/family_authentication.py`)
  and of the SQL sign-ins;
- new messages in the outbox's `rehearsal` credential namespace; and
- the credential writes in Testing Family mail preparation
  (`jobs/family_mail_preparation.py`) and chosen-Family test preparation
  (`jobs/family_mail_test_tasks.py`), which makes
  [#555](https://github.com/epiphany40223/parishkit/issues/555) (bulk
  rehearsal credentials) unnecessary.

It keeps `RehearsalEpoch`, its scheduler initialization, its invalidation at
Start go-live and its fresh start on a return to Testing, and the outbox's
`rehearsal_epoch_id` on Testing mail, which then carries the Production
credential namespace. The outbox namespace check keeps admitting `rehearsal`
for Testing messages already recorded, which go-live cleanup deletes with
the other Testing mail, and the go-live cleanup category check keeps the two
retired category names for the history of earlier go-lives. An entered
`I`, `L` or `O` candidate follows the ordinary not-found path in both modes.

#### Code changes for real Testing credentials

Two code pull requests, each with one forward migration (the next free
numbers when they are written) under the
[post-launch schema policy](../operations/spec.md#post-launch-schema-policy):
each frozen file repeats `SECURITY DEFINER` after every replaced definer
function and ends in a `DO` block that raises unless the new definitions are
installed, tested against the old ones. Both ship before the next go-live
that needs them.

**1. Links in the draft and go-live without link preparation.** Built
(#205 code PR 1; frozen migration 0212).

- `reconcile_families` (`campaigns/family_identity.py`) and
  `campaigns/link_tokens.py` (`extend_active_generation`,
  `_require_current_generation`): after recording the population, seal the
  draft's links with the public token key and call the new definer
  function inside a savepoint (a failure rolls back only the links, is
  logged, and lets the refresh commit); and extend an active generation
  for the current draft in Testing as for a live campaign.
- A new `SECURITY DEFINER` function, `stewardship_draft_links_v1`, that
  only the worker login (`pk_stewardship_worker`, which runs source
  promotion) may execute, following the repository's definer convention: a
  fixed `search_path` (`pg_catalog, public, pg_temp`), `REVOKE ALL ... FROM
  PUBLIC` with `EXECUTE` granted to the worker alone, and a
  `session_user = 'pk_stewardship_worker'` check. It requires the
  work-order lock and the campaign and population rows its caller already
  holds; the current Testing `draft` with no restore review, no active
  generation and no other `building` or `ready` generation; a clean
  population at the current source generation; and a key inventory digest
  equal to the recorded `token_public` inventory. Running as the owner
  skips the worker-only checks that today validate each sealed link, so
  the function repeats them for every link: the ciphertext passes
  `stewardship_valid_sealed_candidate_v1`, its `kid` equals the
  generation's `key_id`, and the digest has the 64-hex-character form. It
  then creates the generation (`building`, current credential epoch and key
  inventory), inserts the links, marks it `ready` against the population,
  sets a transaction-local marker, sets the campaign's active generation,
  and writes one audit event. The worker's own table grants
  (`source/grants.py`) are unchanged apart from `EXECUTE` on it: the
  refresh owner gains no direct write on generations, links, campaigns or
  campaign controls. Because it runs as the owner, the worker-only
  preparation guards (`stewardship_production_token_insert_v1`,
  `stewardship_production_token_write_v1` and
  `stewardship_boundary_scrub_v1`) pass it without change, while the
  generation-state, issuance, credential-scope and activation triggers
  still check eligibility, campaign, epoch and exact coverage on every row.
  This is a deliberate, narrow widening of the refresh owner's authority.
  The migration's `DO` block refuses to run if the current campaign is a
  draft with a `building` or `ready` generation, so none is left from an
  old go-live preparation; afterwards nothing else creates one for a
  draft.
- `stewardship_campaign_runtime_v1`: admit, as lifecycle evidence, a write
  that changes only the active generation (from none) and the version
  columns of the current Testing draft, and only while the definer
  function's transaction-local marker is set, so no other owner-context
  write can set the pointer this way. The write takes no runtime
  `FOR UPDATE` and goes through no campaign control (see the lock order
  above).
- `stewardship_token_issuance_v1`: admit a link into an active generation
  of the current `draft` campaign in Testing (no restore review), beside
  today's `scheduled`/`active` campaign in Production.
- `stewardship_token_activation_v1` (latest in migration 0161): keep the
  generation checks (ready, current credential epoch and key inventory,
  exact coverage of the current population, configuration), and admit only
  the definer function's first pointer for a Testing draft, and reopen.
  Every Testing-cleanup check moves, explicitly, to the confirmation guard:
  `population.rehearsal_epoch_id IS NOT NULL`, the rehearsal credentials,
  Testing (`mode='test'`) submissions and form baselines, and the Testing
  daily, weekly and report-email snapshots. Left in place, they would
  refuse the link step on every refresh of a draft that already has a
  rehearsal and Testing data, the usual case. A PR 1 test makes links on
  such a draft.
- `stewardship_token_gate_release_v1`: release the go-live gate when the
  campaign leaves `draft` through `activate`, instead of when the active
  generation changes.
- `stewardship_campaign_transition_v1`: `activate` requires its
  `token_generation_id` to equal the campaign's active generation and,
  except for the schema owner, the `stewardship_production_confirmation`
  row of this activation and generation, so no login activates without
  Confirm Production's coverage and Testing-cleanup checks.
  `stewardship_campaign_transition_effect_v1`: `withdraw` (Cancel go-live)
  keeps the active generation instead of clearing it.
- `stewardship_token_campaign_effects_v1`: a `scheduled` campaign's return
  to `draft` still ends every Family session, but destroys no link and
  supersedes no generation; close is unchanged.
- The `stewardship_production_confirmation` table: `generation_id` loses its
  `UNIQUE` constraint, because going live again after Cancel go-live
  confirms the same generation, and `preparation_id` becomes nullable, since
  a new confirmation has no go-live preparation (earlier rows keep theirs).
- `stewardship_production_confirmation_guard_v1`: instead of the
  preparation checks, require the campaign's active generation to be
  active, in the current credential epoch, and to hold a link for every
  Portal-eligible Family of the current, clean population; and make the
  Testing-cleanup checks moved from token activation (no Testing
  submission, Testing baseline, Testing daily, weekly or report-email
  snapshot or rehearsal credential, and no current rehearsal).
  `stewardship_production_confirmation_effect_v1`: the activation carries
  the active generation, and catch-up takes its source snapshot from the
  population instead of the preparation.
- `stewardship_catchup_allocation_v1` (and
  `campaigns/catchup_allocation.py`): the catch-up demand's source snapshot
  must equal the population's instead of the generation's, which stays the
  one its links were first made on.
- The scheduler's go-live producer (`campaigns/go_live_sequencing.py`)
  retires, since it has nothing left to request, and the Go live page
  shows the link stage as a check that can fail visibly
  ([Go live page](../admin-portal/spec.md#go-live-page)): a go-live
  started before the draft has links gets them from its own refresh, and
  if that refresh's link step fails, **Refresh and check again** starts an
  attempt whose refresh tries again. Migration 0025's scheduler admission
  and the preparation tables stay, unused by new go-lives, and so do
  Check's link-discard Stopping and Stop failed states, reached only by a
  go-live stopped before the upgrade.
- `local/seed_web.py`'s go-live seeding uses the draft's links.
- The frozen file's `DO` block also refuses to run while a go-live request
  is open (neither cancelled nor activated).

**2. Real credentials in Testing; rehearsal credentials removed.** Built
(#205 code PR 2; frozen migration 0215).

- The outbox checks `outbox_credential_namespace` and
  `outbox_family_test_testing`: admit the Production namespace on Testing
  mail, with `rehearsal_epoch_id`, the link generation and the credential
  epoch all set.
- `stewardship_family_login_v1`, `stewardship_family_assisted_login_v1` and
  `stewardship_credential_scope_v1`: prove real codes and links in Testing,
  bind the session to the current rehearsal, and admit Open form in Testing.
  A real link's digest always uses the `production` label, in both modes:
  the SQL sign-in stops hashing the runtime mode into it, matching the
  Python lookup (`token_digest` in `accounts/cryptography.py`), which
  already labels every link without the `test.` prefix `production`; the
  SQL sign-in's check that a Testing link carries the `test.` prefix goes
  too.
- The Family mail admission and dispatch checks
  (`stewardship_family_mail_write_admitted_v1`,
  `stewardship_family_test_write_admitted_v1`,
  `stewardship_family_mail_reservation_v1`,
  `stewardship_family_dispatch_live_v1` in `family_dispatch.sql`,
  `stewardship_family_test_dispatch_live_v1` in `family_mail_tests.sql`,
  which today requires the `rehearsal` namespace for chosen-Family tests,
  and the retry check `stewardship_delivery_retry_render_v1` in
  `delivery_resolution.sql`): seal and check Testing mail against the
  active generation as Production mail is, and refuse a new `rehearsal`
  message.
- `stewardship_dispatch_family_token_v1` (latest in migration 0073), the
  per-message, lease-bound function through which dispatch reads a
  Family's link: return the real link for Testing mail too (today it
  returns a real link only in Production and reads Testing links from
  `stewardship_rehearsal_credential`), so it no longer names a dropped
  table.
- `stewardship_production_confirmation_guard_v1`, replaced a second time:
  its moved Testing-cleanup check drops the `stewardship_rehearsal_credential`
  test.
- The go-live cleanup functions (`stewardship_cleanup_inventory_v1`,
  `stewardship_cleanup_relation_v1` and
  `stewardship_cleanup_batch_targets_v1`) and
  `campaigns/cleanup_types.py`: drop the `rehearsal_credentials` and
  `rehearsal_macs` categories. A cleanup in progress has already counted
  them, so the `DO` block refuses to run while a go-live request is open.
- Testing mail in flight: the migration writes no message itself. Its `DO`
  block refuses to run while any Testing message in the `rehearsal`
  namespace is `submitting` or `delivery_unknown` (states with no cancel
  edge). A `pending` or `retry_wait` one is cancelled by the dispatcher
  through its ordinary owner path: dispatch's disposition
  (`jobs/family_mail_dispatch.py`) returns `scope_replaced` for a Testing
  message in the `rehearsal` namespace, so `cancel_unsent` cancels it under
  the message's own delivery task claim, with a new `command_id`,
  `finished_at`, the outbox event row and the scrubbed sealed content that
  `stewardship_outbox_state_v1` requires, and the task then finishes. No
  credential is read on that path. A test cancels both a `pending` and a
  `retry_wait` rehearsal-namespace message this way after the upgrade and
  checks that their tasks finish.
- Drop the three retired tables with their rows, their triggers
  (`production_cleanup_protect`, `family_mail_credential_write`,
  `family_mail_fingerprint_write` and the immutability and retention
  triggers) and their functions (`stewardship_rehearsal_credential_mutable_v1`,
  `stewardship_rehearsal_code_mac_retention_v1`,
  `stewardship_rehearsal_reservation_immutable_v1` and
  `stewardship_rehearsal_delete_v1`). Because the policy sets
  `check_function_bodies = false` and `LANGUAGE sql` bodies have no
  dependency tracking, the `DO` block also scans every remaining function
  body (`pg_proc.prosrc`, PL/pgSQL and SQL alike) and raises if one names a
  dropped table, matching whole identifiers (the retired tables' own
  functions, such as `stewardship_rehearsal_credential_mutable_v1`, contain
  the table names and are dropped first); a test proves the scan catches a
  `LANGUAGE sql` body. The fresh-install baseline still creates the three
  tables, because an earlier frozen migration names one, and 0215 drops
  them on every install path.
- Python: `accounts/family_authentication.py`,
  `jobs/family_mail_credentials.py`, `jobs/family_mail_preparation.py`,
  `jobs/family_mail_test_tasks.py`, `campaigns/rehearsals.py`, the models
  (`campaigns/credential_models.py`, `campaigns/models.py`),
  `campaigns/cleanup_catalog.py`, the key code that names the retired
  tables (`campaigns/cipher_rotation.py`, `campaigns/mac_rotation.py`,
  `campaigns/key_retirement.py`), `inspect_login.py`, `load_check.py`, the
  grants (`runtime_grants.py`, `jobs/family_mail_grants.py`,
  `jobs/family_dispatch_grants.py`) and `local/seed_web.py`'s
  `RehearsalFamilyWebDriver`; and the user-facing text that the Admin
  portal, reports and parishioner portal specs mark "Under #205".

#### Production safety with real Testing credentials

These guards keep holding, and the code changes test each one:

1. **Testing mail never reaches a Family.** A `testing_override` envelope
   holds only the Testing recipient; Testing mode never creates
   Production-routed Family mail; dispatch re-checks mode and routing
   immediately before provider submission; and Start go-live requires every
   `testing_override` message to be terminal.
2. **Testing work never counts as live.** Testing mail never satisfies a
   Production occurrence or fulfillment, Testing deliveries are not live
   deliveries, and Testing submissions never become live ones: Confirm
   Production's SQL guard refuses while any Testing submission, baseline or
   digest or report snapshot remains or a rehearsal is current.
3. **Every code, and every link emailed to a Family, keeps working this
   campaign.** No path changes a code, and nothing replaces one Family's
   link; go-live, Stop go-live, Cancel go-live and upgrades keep every
   code and link; restore keeps every one its backup holds; and a
   generation discard or cancel keeps refusing the campaign's active
   generation ("Selected live links cannot be cancelled").
4. **Go-live cleanup deletes Testing detail only.** Its inventory never
   selects a code, code fingerprint, link generation or link token.
5. **A Testing session never becomes a Production session.** Sessions carry
   their mode and rehearsal; Start go-live invalidates the rehearsal and
   its sessions.
6. **Production test sends carry no real credential.** In Production mode,
   mail to the Testing recipient uses placeholders only.
7. **Private token keys stay with `mail-dispatch`.** Testing mail reads its
   Family's token through the same per-message, lease-bound function as
   Production mail.
8. **Sign-in admission is otherwise unchanged:** a dirty population, the
   go-live gate, restore review, Family portal maintenance, the campaign's
   end, eligibility, rate limits and the uniform denial all apply in both
   modes. Only the campaign's start applies in Production alone.
9. **Codes stay out of logs and Admin detail.** Testing mail's retained
   records show the same redacted placeholders as Production mail.
10. **Only Confirm Production or Stop go-live releases the go-live gate.**
    Making the draft's links, during a go-live or not, never touches the
    gate: the gate is released when the campaign leaves `draft`, not when
    its active generation changes.

## Web security and privacy

The implementation follows Django deployment checks and OWASP guidance:

- CSRF protection on every state-changing browser request;
- strict host/origin validation and trusted-proxy configuration;
- HTTPS redirect, HSTS, secure headers, frame denial, MIME sniff prevention,
  and a restrictive Content Security Policy;
- server-side authorization on every object query, export, and job action;
- parameterized ORM queries and output escaping;
- allowlist sanitization for Admin rich text, excluding scripts, forms,
  event-handler attributes, arbitrary styles, and remote tracking content;
- upload signature/type checks, image re-encoding, decompression limits, and
  randomized storage names;
- CSV formula-injection neutralization and safe XLSX/PDF generation; and
- log redaction for credentials, session IDs, access tokens, and Family-link
  secrets, including in debug logging (see
  [production ingress](../operations/spec.md#production-ingress-and-tls)).

Production volumes and off-host backups must be encrypted. Application-level
encryption protects credentials, Family display codes, and other values whose
operational lookup requires reversible storage. Ordinary census data relies on
encrypted storage plus strict role access; field-level encryption must not make
required reporting/search impractical.

## Public information pages

Three pages describe the site to anyone, with no sign-in
([#2354](https://github.com/epiphany40223/parishkit/issues/2354)). Google
needs them before the Admin sign-in's Google Cloud project can be published
and verified (see the
[Google sign-in project](../../../guides/stewardship-deployment-runbook.md#google-sign-in-project)
guide):

- `/about/` (About this site): the application home page. It says what the
  site is (the parish's stewardship renewal site, run with ParishKit
  Stewardship), who uses it (Families with their emailed code or link;
  parish Staff, Administrators and Ministry leaders with Google sign-in) and
  links the other two pages. The Family code page at `/` is not the home
  page: its text is the parish's own and changes with the campaign's state.
- `/privacy/` (Privacy policy): what the site reads, what Families submit,
  what Google sign-in provides, where the data is kept and for how long, who
  can see it, which other services take part, cookies and browser storage,
  and how to ask for a correction. It carries Google's Limited Use statement
  with a link to the
  [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy).
- `/terms/` (Terms of use): short. The site is the parish's tool for its
  parishioners and volunteers; acceptable use; no warranty; the parish's
  contact.

**Grounded text.** Every statement on the Privacy policy must be true of the
code, and each traces to the specification that owns the behavior (the
[data](../data/spec.md), [identity and session
security](#identity-and-session-security), [web security and
privacy](#web-security-and-privacy), [backup](../operations/spec.md#backup) and
[retention](../data/spec.md#retention-and-deletion) rules). A change to any of
those behaviors updates the page in the same pull request. A behavior that
is planned but not built is not described as current.

**Configured content.** The Privacy policy describes only what this
deployment does, so its wording follows the configuration rather than
listing every feature. It reads the current campaign's form modules
(`census`, `ministry`, `financial`) and its note-to-the-parish switch
(`additional_information`), as defined in
the [Campaign](../data/spec.md#campaign) record, which of its
["cannot" boxes](../family-page-designer/spec.md#switches-for-the-three-boxes) are on,
whether it asks
[questions of the parish's own](../family-page-designer/spec.md#privacy-of-the-answers),
and the
deployment's `parishsoft_publication` setting (see the
[publication guide](../../../guides/stewardship-member-requests.md#parishsoft-publication)). A
paragraph about a form step, the pledge and giving history read, the
Ministry leaders' view, or writing back to ParishSoft shows only when the
setting it describes is on; reads the source refresh makes for every campaign
(Family and Member records, ministry rosters, and the contribution summary,
for each Family's Registration date alone) always show. With no current
campaign to read (before setup, during a restore review, or before the first
campaign), the page describes everything the site can collect and says so.
The Terms of use shows its "Pledges" section on the same rule. The first
"ParishSoft" on the Privacy policy links to the ParishSoft website, and the
About page and the Privacy policy (in its closing "About this software" note)
link "ParishKit" to its source repository. The pages
name no campaign and show no Family data.

**Parish values.** The pages are parish-neutral templates. The parish's name,
website and main phone come from the applied
[parish profile](../data/spec.md#parish-and-integrations), and the contact
email is the outgoing mail's Reply-to address (the same value as the
`parish_email` placeholder). These are already validated configuration, so
the pages add no configuration and no schema. Before setup, or during a
restore review, the pages still render, naming "the parish" and leaving the
contact lines out. The "Last updated" date is a constant in the code, changed
with the text; the parish date format shows it.

**Behavior.** The pages answer `GET` and `HEAD` only, on every portal state
(they are outside the Family and Admin namespaces, so neither the setup and
restore gates nor Family maintenance closes them), set no session, CSRF or
other cookie, and load nothing from another site. They use the site layout
and its [site footer](../ui-conventions/spec.md#site-footer).

## Availability and performance

Production targets a recoverable single VM, not high availability. Every
online service has a health check and a restart policy: Docker restarts it when
its process exits. One-shot profiles have neither and are never restarted. A
failing health check restarts nothing: it marks the container unhealthy
([observability and health](../operations/spec.md#observability-and-health)).
A web or worker restart may delay work but must not lose an accepted
submission, approved review decision, or outbox item.

At a reference size of 10,000 Members, 5,000 Families, 500 Ministries, and 100
concurrent Family sessions:

- ordinary cached pages should have a p95 server response below two seconds;
- filtered report first pages should return below three seconds;
- long polls, publication, report emails, exports, and backups are always
  asynchronous, except a small CSV rendered on request from the rows of the
  page it is downloaded from (see
  [campaign read guards](../data/spec.md#campaign-read-guards)); and
- interactive traffic remains responsive while all worker categories run.

These targets also apply with the guarded-download admission limit saturated
by slow transfers. Use the dedicated download pool and reserved database/web
execution capacity defined by the
[operations budget](../operations/spec.md#download-capacity-and-timeouts).

The default participation graph meets these targets through immutable
`CampaignDailyFactSet` materialization keyed by its exact source/submission/
scope/timezone inputs. Source promotions and live submissions enqueue
idempotent rebuild hints. Web, export, and report email rendering share those facts;
no request performs one independent corpus aggregation per campaign day.

Database indexes cover campaign/Family DUID, normalized email/domain, code
fingerprint, the campaign-scoped access-token lookup digest with uniqueness,
submission state/time, Ministry, workflow status, log time/level, and outbox/
task state. Pagination is server-side for potentially large tables.

### Lost transactions

A lost transaction is never a success. Some steps of a transaction may
fail without stopping it: each runs in a savepoint, and its error is logged.
If the connection ends in such a step, though, nothing of the transaction is
stored, and Django ends it without an error. So a transaction whose last step
is such a step raises when it was lost (`refuse_lost_transaction`), and every
work-order and campaign transaction checks this at its end (#4097). A page
then answers 503, temporarily unavailable, never that the change was made.

### Work-order lock scope

This section is the design for narrowing the common work-order lock
(PostgreSQL advisory lock `736220,1`) after the v1 launch. The measurements
behind it are in
[#147](https://github.com/epiphany40223/parishkit/issues/147). Readers
already avoid the lock ([Admin page
snapshots](../data/spec.md#admin-page-snapshots)), and export admission uses a
per-campaign lock ([export admission
order](../data/spec.md#export-admission-order)). What remains is the writers'
steady-state work.

The baseline below is what #147 measured, before changes 1 and 2 in [Ranked
changes](#ranked-changes). The lock is also the admission lock for every
background task step. Each handler's scope is the work transaction, so every
claim, effect, progress or heartbeat transition, in-flight check and scheduler
admission check joins it. Admission then locks the runtime row
(`SystemConfiguration`) `FOR UPDATE`. The busiest holders are:

- ParishSoft refresh staging: one hold per 125-row batch, back to back for the
  whole staging phase. Change 3 removed these holds.
- Fetch admission: one hold per ParishSoft request. Change 3 removed these
  holds.
- Family mail: eight holds per message in the consumer (the claim, the
  PREPARING progress, the effect, the submission, two in-flight checks, the
  outcome and the completion).
- The scheduler's admission check of each due row, repeated on every sweep
  until a consumer claims the row: about six holds per message during a
  launch-size backlog.
- The scheduler's Family schedule sweep: 20 of its 43 holds per idle loop,
  even when nothing is due. Change 5 removed these holds.

Because these holders all serialize with each other, a Family login waits too.
A login takes the runtime row `FOR SHARE`, so it waits for every admission
transaction that holds that row `FOR UPDATE`.

Changes 1 and 2 change this baseline for Family mail only. Its sending
admission takes the runtime and credential rows `FOR SHARE`, so logins no
longer wait for sending, and a message joins the lock fewer times: the
PREPARING progress commits with the effect, and the SQL in-flight check runs
at most once a second, so a typical half-second send needs none. Preparing
the messages still locks the runtime row `FOR UPDATE`, so logins do wait for
that.

Scheduled Family mail has since moved to the
[bulk Family send](../background-processing/spec.md#bulk-family-send), with no
switch back since #2520: one hold of the lock covers several messages and aims
to stay within 0.75 seconds. The per-message steps above remain for a message
that a batch cannot finish, and for all sending (not planning or preparing)
while the operator's `per_message` transport fallback is on.

The configuration installer holds the lock once for each change, from its last
check before the YAML switch until the activation has ended
([#4091](https://github.com/epiphany40223/parishkit/issues/4091)). In
a test with one prepared email it lasted under 0.1 seconds; it grows with the
emails still waiting, which the activation cancels one by one.

#### Invariants

Any narrower scheme must keep what the lock provides today:

1. **No deadlocks.** Writers take one global order: the work lock, then task
   root and run rows, then domain rows.
2. **Atomic admit-then-write against transitions.** A transition sees every
   write admitted before it, and any admission after it sees the transition.
   Transitions include lifecycle and controls, configuration and credential
   activation, mode changes, restore holds, purge and go-live gates, and
   source promotion.
3. **Exclusion around shared mutable state.** Examples are the source pointer,
   the per-campaign submission sequence, and the runtime row.
4. **SQL guards stay the backstop.** Nearly 60 SQL functions take the lock
   themselves, and most guards on writer tables refuse a transaction that does
   not hold it in `ExclusiveLock` mode.

#### Design

Split the order into two tiers.

- **Transitions keep the exclusive work lock.**
- **Steady-state work on one entity** (one task's steps, one message, one
  Family, one source attempt) holds that entity's own lock instead: a row lock
  or an advisory key. Two mechanisms keep it ordered against transitions:
  - **Share the rows transitions update.** This needs no schema change. The
    work takes the runtime, campaign, credential and source-lease rows
    `FOR SHARE` (or the lease row `FOR UPDATE`) before any task row. Every
    transition already locks those rows `FOR UPDATE` after the work lock, so
    the two still exclude each other. The exclusion does not depend on that
    explicit lock: any `UPDATE` of a row first takes a row lock that
    conflicts with `FOR SHARE`, so a writer that skips the explicit lock
    still waits for the shared work to commit.
  - **Hold the work lock in shared mode.** This needs a schema change. Guards
    must accept `ShareLock` together with the entity's key, and functions that
    take the exclusive lock must not upgrade a shared hold.
  - **Publish nothing; verify under the lock at completion.** This needs no
    schema change. Work whose writes nobody else can see yet takes neither
    the work lock nor the rows transitions update. A source refresh's
    staging is the example: snapshot membership and payload versions become
    source truth only when the snapshot is promoted. The work locks only its
    own task, lease and entity rows, and reads its admission without row
    locks, so it can stop early. The step that publishes takes the
    exclusive lock and re-verifies the whole scope. A transition that
    commits in between is then always seen before anything becomes visible.
    The worst case is wasted work in an attempt that is then refused. Change
    3 uses this pattern, and so may the parts of changes 8 and 9 that only
    read or stage (attempt start, the decode and validation before
    promotion). Change 9's Family writes and change 7's submissions publish
    as they go, so they cannot.

Three rules apply to every narrowed path:

- Never upgrade a lock inside a narrowed transaction. In particular, a
  transaction that takes the runtime row `FOR SHARE` must not later lock it
  `FOR UPDATE`. A Family login holds the same share, so the upgrade can
  deadlock with it.
- Take locks in a fixed order: the runtime row, then the campaign, then the
  task root, then the task run, then the entity's rows.
- Take singleton rows only `FOR SHARE` during admission.

#### Ranked changes

The changes are ranked by benefit to the launch send and to Family
responsiveness, against risk.

| Rank | Change | Schema | Risk |
| --- | --- | --- | --- |
| 1 | Family mail sending admission locks the runtime and credential rows `FOR SHARE`, so logins stop waiting for mail | no | low |
| 2 | Fewer lock takes per Family message: the PREPARING progress joins the effect, and the SQL in-flight check runs at most once a second | no | low |
| 3 | Source fetch admission and staging batches leave the work lock: lock the task, lease and snapshot rows, and read admission without locks | no | medium |
| 4 | The scheduler does not re-admit a due row it hinted within the last 45 seconds, while keeping the due-work health proof | no | medium |
| 5 | Family schedule sweep skips, without the lock, Families whose groups cannot change, with a periodic full sweep | no | medium |
| 6 | Task steps (claim, progress, heartbeat, settle, in-flight check, scheduler admission) in shared mode with a per-task key | yes | high |
| 7 | Family form issue and submission in shared mode with a per-Family key, plus a campaign row lock for the submission sequence | yes | high |
| 8 | Source attempt start and snapshot completion leave the work lock | yes | medium |
| 9 | Promotion precomputes its read-only Family inputs outside the lock and applies the effects in a short, verified step | partly | high |

**Change 3** has the largest effect on the launch send while a refresh runs.
Issue #147 implemented it without a schema change. A full refresh of a
1,100-Family parish used to take the lock about 190 times and hold it for
21–24 s, about 85% of its database time. It now takes it about 40 times and
holds it for 2–5 s. What remained was 24 task progress transitions at about
15 ms each (20 staging reports, one per 500 staged rows, and the fetching,
first staging, validating and promoting reports), the attempt start,
snapshot completion and promotion. Staging progress is now spaced by time
too (below), so a full refresh makes about 6–10 progress transitions: the
fetching, first staging, validating and promoting reports, plus a few
staging reports in between.

A fetch admission and a staging batch are each a source step: one short
transaction outside the work lock. They publish nothing. A fetch admission
reserves the source lease for one request. A staging batch writes only its
own attempt's snapshot membership and immutable payload versions, which
become source truth only at promotion. Each step:

- waits out a configuration activation in progress;
- locks the task root and run with the claim's fence, then the source lease
  with its fence, then (for staging) the snapshot row, the order every other
  holder of those rows uses;
- reads the request's admission (runtime row, campaign, work gates, tenant,
  window and credential fingerprint) without row locks.

That admission read stops a stale attempt early but is not the proof. It
takes no runtime or campaign row lock, because transitions lock task rows
and the runtime row in both orders, so a step holding both could deadlock
with one of them. Snapshot completion's ready transition and promotion keep
the exclusive lock and the `FOR UPDATE` admission and re-verify the
attempt's whole scope, so a transition that commits while staging runs is
always seen before anything is published. The SQL membership guard still
refuses staging unless the snapshot is staging and its lease and task are
live.

The other holders of the source lease are scheduler supersession, setup
completion, compaction, credential switching and promotion. All of them
serialize on the lease row and the task fence. Compaction and rejection touch
only rejected or compacted snapshots, and a credential or window switch is
refused at the next step and, for certain, at completion.

A holder of the work lock that locks the lease row can now wait for one
source step to commit. The scheduler's hint or claim admission of a queued
second refresh is the main case. It also holds the runtime row
`FOR UPDATE`, so a Family login waits too. Before this change that holder
waited for the step's work lock instead, so the waits were already serial.
What is new is that other work-lock waiters queue behind the holder for
that time. The wait is bounded by one step (a staging batch is 15–280 ms).
On the common path, where hint and claim admission check for a live
lease, they read the lease with `SKIP LOCKED` and treat a row locked by a
step as busy, as they already treat a live lease, so they never wait. Setup
admission reads the lease without a row lock. Its answer is advisory,
because acquisition locks the row and rechecks both deadlines.

A few rarer admissions still lock the lease `FOR UPDATE` under the work
lock, and so may wait for one step:

- a hint or claim whose full-refresh fallback failed or was cancelled
  (the drain check);
- the recovery hint for an abandoned root;
- the safe-cancel, permanent-failure and retryable-failure actions.

Each waits at most one step, and none can deadlock: a step never waits for
the work lock, and it takes its row locks in the same order (task root,
task run, lease, snapshot).

A refresh's inputs step reads source corpora outside the lock too, with no
schema change. A quick update's base (before #1147 removed quick updates)
was the whole current snapshot, and a current snapshot that predates
recorded derived counts is counted from its rows. Both reads used to run
inside the inputs' work-order effect: about 200 ms of its 220–265 ms hold
for a quick update at 1,100 Families. The
effect now holds the lock for about 50 ms. It still verifies the attempt
and its scope, and that the snapshot's base is the current snapshot. The
corpus is read after it commits, through the snapshot read (the promoted,
uncompacted snapshot row held `FOR SHARE`), and a promoted snapshot's rows
are immutable. Promotion, and recording an unchanged update, require the base
to still be current, so nothing read this way can be published stale.

Snapshot completion is split the same way, the no-schema part of change 8
(#895). Validation is a source step: it reads the staged manifest, checks
the counts and every relationship, computes the content digest, and counts
the changes against the base. Only the one-row ready transition stays under
the exclusive lock, with the attempt's whole scope re-verified there. On a
local corpus of about 10,000 rows (1,100 Families), validation was 75–115 ms
of a 150–220 ms completion hold. The rest is the snapshot guard, which
re-derives the counts, digest and relationships from the membership when the
state becomes `ready` and refuses any difference. That makes the split safe:
only the attempt's own owner can add membership, the membership guard
refuses updates, and evidence that went stale is never frozen. Moving the
guard's own check off the lock needs a schema change; it is what remains of
change 8, with the attempt start.

The guard's re-derivation is also planned with statistics that predate the
new snapshot's rows, because the statistics trigger runs `ANALYZE` only after
the guard. On the same local corpus, three or four full refreshes in a row
held the lock for 820–945 ms at the ready transition, against 96–164 ms when
the membership tables were analyzed just before it (#895). Whether
autovacuum's analyze runs during staging in Production decides which of the
two a refresh sees.

Change 9's first slice moves promotion's read-only Family work off the lock
with no schema change (#895). After the ready transition, a source step
(task root, task run, lease, then the snapshot row `FOR SHARE`, checked as
this claim's `ready` snapshot) decodes the snapshot's Family corpus and
derives each Family's corpus-only eligibility: its status flags, reasons and
canonical head addresses. That is safe for the same reasons as the inputs
read above. A ready snapshot's membership is immutable (inserts only while
staging, no updates), payload versions are content-addressed, and deletes
touch only compacted or rejected snapshots under the source lease this
attempt holds. Promotion uses the result only for the very snapshot it
promotes, after the usual scope, fence and organization checks. It applies
the suppressions it reads under the lock, so a bounce that lands in between
always counts. Any other snapshot, or no precomputed result (setup
completion, or a precompute that found an inconsistent corpus), decodes
under the lock as before. The Family writes, codes, proposals, Ministry
requests, pointer switch and audit record stay in the one exclusive
transaction. FamilyCampaign rows are still locked `FOR NO KEY UPDATE` in pk
order before any in-memory version bump. With 1,100 Families and a draft
campaign, the steady-state promotion hold went from 317–394 ms to
223–281 ms, and a campaign's first promotion (which allocates every Family
code) from 675–730 ms to 584–619 ms.

The rest of change 9 needs no precompute table either. The work left under
the lock publishes as it goes: every Family row's generation, codes, the
population evidence and the derived responses. A stored plan would be
trusted no more than the worker's statuses are today. What remains is
Python-side cost in the locked Family update and the effects' repeated
attempt checks, each a few tens of milliseconds.

Staging progress is spaced by time as well as rows (#895), with no schema
change. Each report is a task transition under the work-order lock. Spaced
only by rows (one per 500), a full refresh at 1,100 Families made about 20
of them, one every 150–250 ms while it staged. A staging report now waits
for 500 rows and 2 seconds since the last report, so a refresh makes only a
few. The first staging report and the validating report, which carries the
final count, are unchanged, and the same transitions take the same locks in
the same order. Progress renews no lease, so a sparser report mainly
changes how often the Admin page's count moves. The task's progress history
gets sparser in the same way.

The guard's check was also slow for a reason of its own: it ran with planner
statistics that predate the new snapshot. The completion trigger analyzes
the membership tables only after the ready transition, so the guard planned
its corpus queries as if the new snapshot had no rows. At 1,100 Families
that held the lock for 1.1–1.2 s on every refresh after the first, about
1 s of it in `stewardship_source_corpus_evidence`. Migration 0086 (#895)
adds the worker-only definer `stewardship_source_snapshot_analyze_v1`, and
a refresh calls it in its own source step after the last staging batch.
`ANALYZE` needs table ownership, and the `MAINTAIN` alternative would also
let the worker lock the tables in any mode, so the definer runs as the
schema owner. It refuses unless the snapshot is still staging with its live
fenced owner. `ANALYZE` takes `SHARE UPDATE EXCLUSIVE`, which no read,
write or row lock conflicts with. A wait past 5 s, or a run past 30 s, is
logged as a timeout and the refresh goes on with today's statistics. The
trigger still analyzes at completion, for setup loading and as a safety
net. The ready transition now holds the lock for 110–120 ms, and the guard's
check takes 26–30 ms of that.

A new campaign's first load has the same problem one step later (#1932).
Promotion bulk-inserts the campaign's `stewardship_family_campaign` rows and
their `stewardship_family_eligibility` history, and the scheduler reads its
Family planning inputs within about 15 s. Until autovacuum re-analyzes those
tables, their statistics know only earlier campaigns. The planner then
estimates one row for the new campaign and re-aggregates the history once
per Family: 0.89 s instead of 0.01 s at 2,700 Families, and quadratic in the
population. Migration 0172 adds the worker-only definer
`stewardship_family_campaign_analyze_v1`, built like 0086's: it runs as the
schema owner and refuses unless the campaign can still receive Family
effects. When a promotion inserts a campaign's first Family rows, the worker
calls it once, after that promotion commits and never inside it, with the
same 5 s lock and 30 s statement limits. A timeout is logged as one, any
other database error is logged as a warning, and neither fails the
already-committed load: autovacuum still analyzes the tables later. Later
refreshes of the same campaign do not call it, because its `campaign_id`
is already in the statistics.

**Change 4** is only an optimization. A hint is advisory, and the consumer
rechecks admission under its own locks, so a skipped re-check costs nothing.
However, the due-work health sample counts each admitted row. A row skipped
because it was hinted recently must still count as recently admitted, not as
unknown. #394 implemented this change before launch; the [durable
scheduling](../background-processing/spec.md#durable-scheduling-and-task-execution)
spec describes the behavior.

**Change 5** plans a Family only when its inputs or the campaign clock can
change its plan, with an hourly full sweep. #640 implemented it without a
schema change. An idle loop takes no work-order lock; the [Family schedule
sweep](../background-processing/spec.md#family-schedule-sweep) spec
describes it.

The other scheduler producers also take the work-order lock only when a
read without it finds something to do (#715), with no schema change. The
[durable
scheduling](../background-processing/spec.md#durable-scheduling-and-task-execution)
spec describes those reads and why each covers its locked pass.

**Changes 6–8** need schema changes, which the v1 schema freeze deferred.
Change 9's first slice did not (above). The SQL functions to change are:

- the task, delivery and Family guards that assert `mode='ExclusiveLock'`
- `stewardship_delivery_new_hold_v1` and `stewardship_control_guard_v1`,
  which take the lock themselves
- `stewardship_refresh_attempt_guard_v1` and
  `stewardship_refresh_snapshot_completion_v1`
- the `SystemConfiguration FOR UPDATE` in the baseline and submission guards

## Accessibility and client behavior

This general rule lives in the [UX conventions](../ui-conventions/spec.md#accessibility-and-client-behavior),
which have precedence for it.
