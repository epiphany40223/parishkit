# Stewardship operations and quality

This specification defines developer/production Compose environments,
credentials and durable volumes, release images, backup/restore, monitoring,
and validation. Shared ParishKit repository/release rules remain in the
[top-level specification](../../intro/spec.md).

## Compose files and images

The repository provides a base Compose definition plus a development overlay.
Running the documented development command on Linux, macOS, or Windows starts
a usable HTTP environment without TLS. Source, templates, and static inputs
are bind-mounted from the checkout so ordinary changes reload without
rebuilding the application image.

Production Compose is not checked in: the runtime provisioning command renders
it from the typed deployment configuration into the runtime root, and the
image-retargeting command is the only way its image changes afterward (see
[startup and upgrades](#startup-and-upgrades)). It references one immutable
GHCR image digest, never a host
checkout. It includes web, general worker, dedicated mail-dispatch worker,
scheduler, configuration installer, target-specific
credential installers, PostgreSQL, Valkey, and Caddy services from the
[architecture](../architecture/spec.md#technology-and-component-model), and
one-shot profiles such as the backup worker and the off-site uploader. Only
Caddy publishes host ports. PostgreSQL/Valkey are on an internal network;
workers/scheduler have no inbound public ports. Development Compose preserves
the same key-mount and queue separation.

One application image contains package code/static build and supplies web,
worker, scheduler, migration, bootstrap, backup, and restore entry commands.
It runs as a non-root UID, has a read-only root filesystem where practical,
uses `/tmp`/declared volumes for writes, includes health checks, and handles
termination signals. Third-party database/proxy/broker images are official,
pinned major/minor lines, and updated to supported security patch releases.
Every rendered service that runs the application image, one-shot profiles
included, sets `oom_score_adj: 500`, while PostgreSQL and Valkey keep
the default, so under host memory exhaustion the kernel kills an application
process (an online service restarts; a one-shot run fails and is re-run)
before the database (#392). Caddy has 600: if memory runs out, the proxy is ended
before an application process of ordinary size, because it comes back by itself
within seconds and holds nothing. Until then a browser gets no answer, and what was
being sent has to be sent again. No service has a hard memory or CPU limit until
peak use per service is measured: a limit set too low would kill web or a
large export mid-campaign.

The image also carries three host files in
`/usr/local/share/parishkit-stewardship/host/`: the upgrade's host half
(`stewardship-upgrade-host.sh`), the image clean-up script
(`stewardship-prune-images.sh`) and the read-only "is anything running" query
(`predeploy.sql`), each byte for byte the checkout's. Beside them is the
updater's zipapp (`parishkit-stewardship-update`), built in the image build
from the same source with its Stewardship version stamped in, the same bytes
as a rebuild from the checkout (#3582). They are owned by root and writable
by nobody; the scripts and the zipapp have mode 0555 and the query 0444. The
image's signature covers them, so a host that has verified the image can take
them from it instead of from a checkout. The scripted upgrade still uploads
its own; `parishkit-stewardship-update --now` takes them from the image
(#3549), on a server set up for updates, which none is yet. It takes the
new updater from the image too, and puts that in its own place before it
installs the release
([HT-R-048](../../host-tooling/spec.md#updating-itself-first)); the first
updater on a server is put in place by a person
([P-12](../../host-tooling/spec.md#re-runs)). The
[host-tooling spec](../../host-tooling/spec.md#stewardship) says what the
shared updater takes from the image.

Release-tag workflow builds the application image from the tagged commit
after that commit's full validation, pushes
`ghcr.io/<repository>/stewardship:<version>` plus the immutable commit tag, and
records the pushed digest in the GitHub Release, since the deployment names
the image by digest. Before the digest is recorded, the workflow pulls the
pushed digest back, runs it offline (its version, `collect-static` and the
bundled `pg_dump`) and compares its host files with the tagged checkout's,
since a host will run them as root: exactly those three and the updater, with
the same bytes (the updater's those of a rebuild from the checkout) and the
owner and modes above, read without running anything in the image (#3473
and #3582). It then makes and proves the digest's schema fingerprint
([HT-R-045](../../host-tooling/spec.md#the-schema-fingerprint), #3496), signs
the digest and attests its build provenance and SBOM,
and writes, attests and verifies the release record, as the host-tooling
spec's [release assets](../../host-tooling/spec.md#release-assets)
(HT-R-007) require (#3216); a failure of any of them publishes no release
(#392). The release helper and the upgrade runbook verify the provenance
with `gh attestation verify` before the digest is deployed. Besides the
image, a release ships only its record, *(Proposed, #3689)* the installer and
*(Proposed, #3215)* its one-command script: its GitHub Release has notes, which name the digest, and those assets, and no
Python wheel or sdist
(Administrator, 2026-12-15, #3241: nothing used them; those of releases up
to 1.48.0 stay).
Merging the release pull request is the release, and needs a human's
authorization
([Versioning and releases](../../intro/spec.md#versioning-and-releases)). For
v1 the image is `linux/amd64` only; the `linux/arm64` image and SBOM are
[deferred](../../../plans/stewardship/v1-launch.md#cut-from-v1) past the
launch. A weekly Security scan workflow, separate from CI and release
evidence, checks the images and dependency locks for published
vulnerabilities (#2427; see
[Supported dependency lines](../../../development/stewardship.md#supported-dependency-lines)). The
[release image guide](../../../guides/stewardship-release-image.md#the-pushed-digest-is-smoke-tested-and-attested)
holds the details.

## Runtime storage

`PARISHKIT_ROOT` or `/opt/parishkit` remains the default path root:

| Path | Stewardship use |
| --- | --- |
| `config/` | Deployment YAML, versioned Stewardship authority, active manifest, and non-secret Compose/operator files |
| `credentials/` | Google, ParishSoft, Slack, application, backup secrets |
| `cache/` | The release's collected static files, and those an upgrade replaced |
| `logs/` | Optional JSONL/container log exports |
| `reports/` | Authorized temporary generated exports |
| `run/` | Locks, bootstrap markers, health/runtime state, isolated persistent service storage |
| `backups/` | Sealed [backup](#backup) sets, one directory per run, kept under the backup runbook's [retention](../../../guides/stewardship-backup-runbook.md#retention) |

PostgreSQL data, Valkey state, Caddy ACME state, and uploaded media default to
durable host bind mounts at `<root>/run/persistent/postgresql`,
`<root>/run/persistent/valkey`, `<root>/run/persistent/caddy`, and
`<root>/run/persistent/media`. The root is resolved before Compose renders, so
changing `PARISHKIT_ROOT` relocates every default store. Provision these paths
for their respective service UIDs; generic run/temporary cleanup must never
traverse `run/persistent`. Each store remains independently overridable by
deployment CLI/YAML.
Container replacement/restart/upgrade must not remove durable storage.

The export root and its subdirectories use owner-only mode `0700`; generated
exports and their temporary files use owner-only mode `0600` from creation,
including before atomic rename. Export generation, authorized download, and
cleanup services use the owning application UID for these mounts. Provisioning
and startup validate ownership/modes on configured export paths. The proxy has
no export-storage mount. These rules also apply to overridden paths and
development storage; no intermediate export file may use permissive defaults.

Credential files/directories use the shared restrictive modes. Compose mounts
each secret read-only only into services that need it; mounting the whole
credentials directory into an application service is prohibited, with one
exception: the one-shot `backup-worker` profile mounts it read-only, to seal
it into each backup set, on a network with no route out. Apart from that
profile, token public keys are available to `web`, `worker`, `scheduler` and
`mail-dispatch`, while
token private keys are mounted only into `mail-dispatch` (and the
`token-key-rotation` profile, once it exists) and their own credential
installer, which holds that directory writable, except for initial
provisioning by the
[offline bootstrap profile](#offline-bootstrap-profile), and the Google
Workspace credential only into `mail-dispatch`, the one-shot
`backup-uploader` profile, which copies sets to Google Drive with it, and its
own credential installer, which also uses it for the off-site backup folder's
**Test access** check. The scheduler, web, general
worker, report/export jobs, and ordinary maintenance commands cannot read the
private token-key path. Images, Compose files, logs, exceptions, backup
metadata, and support bundles never contain credential values.

**Which credential installers run**
([#3901](https://github.com/epiphany40223/parishkit/issues/3901)). Of the
twelve `credential-installer-*` services only those of ParishSoft, Google
Workspace and Slack are started: nothing sends the others a credential, and
each would hold about 90 MB only to wait. The other nine are still rendered,
with their login, address, access rule, mounts and place in the connection
budget, but under a Compose profile named after the service, so no `up`
starts one unless it is named. System health leaves out what they once
reported. A feature that sends one of them a credential must start it again,
by adding its target to `service_boundaries.ROTATING_TARGETS` or by a rule of
its own.

Among online services, only `config-installer` mounts
`<root>/config/stewardship` read-write; the sole initial-provisioning exception
is the [offline bootstrap profile](#offline-bootstrap-profile). Other
online services either mount its active manifest/versions read-only for startup
verification or consume the matching PostgreSQL materialization. Each
`credential-installer-*` instance mounts a separate target subdirectory read-
write plus only its own handoff private key and queue. Consumers mount the
resulting individual credential file read-only, with one exception: `worker` and
`mail-dispatch` mount the ParishSoft, Google Workspace and Slack target
subdirectories read-only, so a running consumer sees a replacement the
installer renames into place. They mount them in every rendered topology,
`compose-initial.json` included, from before setup's first key exists, so
setup needs no recreation either
([setup credential pickup](#setup-credential-pickup)). Each service still
mounts only the targets it consumes: `worker` the ParishSoft and Slack
directories, `mail-dispatch` (and the `backup-uploader` profile) the Google
Workspace one. *(Proposed,
[#3590](https://github.com/epiphany40223/parishkit/issues/3590))* The one-off
that tells Administrators of a failed update runs in the `mail-dispatch`
service and may be given the Slack directory too, read-only, for that run alone
([`notify`](../../host-tooling/spec.md#stewardship)). Each such subdirectory
holds only the target's working credential and its sealed replacement
journal, which the consumer cannot
decrypt. See
[replacing an integration key](../../../guides/stewardship-credential-installers.md#replacing-an-integration-key-from-the-web).
Neither installer class receives
the whole credentials directory, broad host paths, Docker socket, campaign
answers, or unrelated secrets. Behind the site's proxy, `web` and `worker`
alone also mount the updater's status directory, read-only, and `web` alone
the directory of the update policy, writable *(Proposed,
[#3214](https://github.com/epiphany40223/parishkit/issues/3214))*: the two
mounts outside the runtime root, and the two that Docker may make the source
of ([the policy and status directories](../../host-tooling/spec.md#stewardship)).
The policy says when the server may update itself, never what it installs, and
holds no secret. Compose and
runtime tests inspect these mounts and service identities.

The application backup container mounts the configuration, credentials and
media trees read-only, and each backup set holds a copy of them, sealed to a
key whose private half a person keeps off the host
([Secret escrow recovery verification](#secret-escrow-recovery-verification)).
The plaintext backup manifest never holds a credential value, and copying
credential files into an application database or report is prohibited. No key
needs a collision-only copy any more; the copies of collision-only MAC keys
in backup sets that still hold
[retired rehearsal reservations](../architecture/spec.md#retired-rehearsal-credentials)
age out with those sets.

Only the `backup-worker` profile makes a backup: the host's cron runs it, and
its request mode, also run by cron, takes the requests an Administrator makes
in the portal. The web service only records such a request and never receives
the backup-target credential. Routing backups through a dedicated queue is
deferred ([Backup](#backup)).

### Secret escrow recovery verification

There is no separate secret escrow, and no command makes or verifies one: the
[v1 launch scope](../../../plans/stewardship/v1-launch.md#reduced-for-v1)
defers it. The credentials are in each backup set instead, sealed to the
[backup encryption key](#backup-encryption-key), as the
[backup guide](../../../guides/stewardship-backup.md) explains. A set holds
only what is under the credentials tree: a deployment that overrides a
credential or password file to a path outside it must copy that file off the
host itself
([known limitations](../../../guides/stewardship-backup-runbook.md#known-v1-limitations)).
The operator proves that the credentials can be recovered by
[checking the kept keys](../../../guides/stewardship-backup-runbook.md#checking-the-kept-keys)
and by the
[restore drill](../../../guides/stewardship-backup-runbook.md#restore-drill).

No service ever receives the private key. A check or drill never prints a
key, a credential or a decrypted record, keeps decrypted files in a private
directory and deletes them afterwards. A drill on a disposable host never
reaches a production provider, writes to ParishSoft or releases the site.

## Production ingress and TLS

Caddy terminates TLS, redirects HTTP to HTTPS, obtains/renews public
certificates automatically through ACME/Let's Encrypt, serves static assets,
and proxies dynamic traffic. Production requires a DNS hostname pointing to the
VM and inbound ports 80/443. Caddy's data/config volumes persist account and
certificate state across upgrades.

Static assets keep fixed names (for example `ui-v1.js`), so Caddy sends them
with `Cache-Control: no-cache`: browsers may keep a copy but revalidate it
against the file server's `ETag` on every use, and a mid-campaign fix to a
script or stylesheet reaches returning Families on their next page load.

Static text files (CSS, JavaScript, SVG, JSON, plain text and HTML) are
sent gzip-compressed to every browser that accepts gzip
([#3095](https://github.com/epiphany40223/parishkit/issues/3095)), without
Caddy compressing anything itself. `collect-static` writes a `.gz` copy
beside each such file of at least 1 KB that compression shrinks by at least
a tenth. It does so in the same run and the same empty directory as the
originals, so a copy can never be older than its file. The copies are
deterministic (gzip level 9, no file name or time in the header), so the
same release always collects the same bytes. Caddy's `file_server` serves
them through its `precompressed gzip` option: it sends a copy's stored
bytes with `Content-Encoding: gzip` when the request's `Accept-Encoding`
admits gzip, and the original otherwise. Every static response carries
`Vary: Accept-Encoding`, the two forms have different `ETag`s, and both keep
the `Cache-Control: no-cache` above. The Caddyfile still has no `encode`
directive, which would compress at runtime with the compression library
whose findings the Security scan ignores as unreachable
([#2450](https://github.com/epiphany40223/parishkit/issues/2450)); the
`precompressed` option only picks a file and reaches none of that code.

Before writing those copies, `collect-static` empties every whole-line
comment in the first-party scripts and stylesheets it collects
([#3109](https://github.com/epiphany40223/parishkit/issues/3109)):
Stewardship's own and the shared family layer's, never a third-party file
(a `vendor/` folder, a `.min` bundle, or another package's static files),
whose licence comments must stay. A line whose first non-blank characters
are `//` (scripts only), or a `/* … */` comment that starts a line and whose
`*/` ends one, becomes an empty line: its line ending stays, so every line
keeps its number and every code line its columns, and a line number from
production points at the same line of the source at the release tag, with
no source map. Comments that share a line with code, licence comments
(`/*!`, `@license`, `@preserve`) and tool directives (`//#`, `//@`, `/*#`)
stay. Each kept line is read for strings, template literals, regular
expressions and comments, because inside a template literal a line that
starts with `//` is text. Where a `/` may divide or start a regular
expression and the token before it does not settle which, the line is read
both ways; the readings that are valid code must end it alike. A file ships
unchanged when its reading is ambiguous to this reader: the readings
disagree, or a line holds a form it does not follow (a string continued with
a backslash, a comment opened after code that the line does not close, an
HTML-like comment, an unclosed `url(` in a sheet, a line ending other than
LF or CRLF). It also ships unchanged when reading it would take more than a
fixed multiple of its size, when it is not UTF-8, or when the reader fails
in any way, so a fault here never stops `collect-static`. The result
depends only on the file's name and bytes, so collections stay
byte-identical, and the gzip copies are made from the emptied files.
Nothing else changes: the Content Security Policy uses no hashes, nonces or
Subresource Integrity, and file names have no content hash. The Django
development server still serves the source through the static finders;
pk-local and the development deploy run `collect-static`, so they serve
what production serves. The browser tests' static server passes every
script and sheet it serves through the same function, so they run the
shipped bytes. A browser test parses every first-party script and sheet
before and after, scripts with acorn and sheets with the browser's own CSS
parser, and requires the same tokens at the same lines and columns and the
same rules.

Caddy has explicit highest-priority matchers that answer a bare 404 for `/health/live`, `/health/ready`, and `/metrics` before
the catch-all application reverse proxy. Container health checks and authorized
metrics clients call the application service directly over the internal Compose
network.

When no web replica answers, for example while an upgrade has web stopped,
Caddy answers every request with its own self-contained maintenance page ("We're
updating the site"): HTTP 503 with `Retry-After: 120` and `Cache-Control:
no-store`, inline styles only (drawn in the
[shared design tokens](../ui-conventions/spec.md#shared-visual-style)), no
scripts or application assets, and a strict Content-Security-Policy. Only
the proxy's own upstream failures (502 or 503) select it: a refused dial or
no available upstream, as during an upgrade, but
also an upstream connection reset mid-request (a worker killed or out of
memory), whose 502 is shown as this 503 page and recorded as 503 in the access
log. An application response, including an application 500, passes through
unchanged, and an upstream timeout (504) is not treated as an upgrade. (A later
refinement could match only the connection-refused error.) A failed upgrade
leaves the page up until the upgrade is re-run or rolled back, so the page
also says to contact the parish office if this lasts more than an hour. It
gives no telephone number: the proxy's configuration holds no parish details
([#4081](https://github.com/epiphany40223/parishkit/issues/4081)). Caddy holds no startup interlock, so it keeps running through offline
upgrade work; web still holds the interlock, so nothing behind Caddy runs
during that work.

The application trusts forwarded scheme/client information only from the
single configured proxy hop. Caddy access logs leave out the whole request
(address, path, query, headers and cookies) and the response headers. Exact Family-
code searches are POST-body-only and therefore never enter access-log URLs.
Application logs hold the same line even with debug logging on: the shared log
formatter replaces the `/access/` segment (also when %-encoded) and every
query-string value with `[redacted]`, keeping the route and parameter names, as
in `/access/[redacted]`. Within a request it also scrubs that request's link
token and its `code`, `state` and `token` query values wherever they appear in
free text, including exception text.
Upload/body/time limits protect the app without blocking configured logo/export
workflows. Every route admits a request body of up to 6 MB, or 8 KB with a GET or
HEAD, which none of our pages or tools sends with a body. Three routes admit
more: hosted-file uploads, defined with the buffering of `/files/` responses
by [hosted files](../hosted-files/spec.md#operations); the past-campaign
archive Review (one file per request), defined by
[campaign history](../campaign-history/spec.md#validation); and a new site's
upload of [last year's starting
file](../campaign-setup-file/spec.md#a-new-sites-upload)
([#527](https://github.com/epiphany40223/parishkit/issues/527)). Each of their
views refuses an oversize `Content-Length` before reading the body, with its
own plain-language message. Caddy's limit on each of those routes sits above
its view's own, by one MiB or a little less, so the view explains a refusal;
Caddy stays only a backstop for a body over its own limit
([#2435](https://github.com/epiphany40223/parishkit/issues/2435)). The
bounds are stated once, in those feature specs.

Caddy receives a form whole before web sees the request
([#4282](https://github.com/epiphany40223/parishkit/issues/4282)), so web never
waits for an ordinary form: `request_buffers`, on every proxied route, is a little
larger than the ordinary 6 MB limit. Its memory grows with the bytes that arrive,
to at most about twice their number, and is kept until the answer has been passed
on. A body over its limit still gets the answer
described below, and one that is not complete in its time is still cut off. The three
larger routes get the first 7 MB of a body this way; each of their views checks
the CSRF token, in the `X-CSRFToken` header, and the role before it reads the
body. The parish's images (`/branding/`) are answered through the same
response buffer as [hosted files](../hosted-files/spec.md#public-serving). The
30-second body-read timeout is shared by every route but the starting file's,
which has [more time](../campaign-setup-file/spec.md#a-new-sites-upload) as long
as the file keeps arriving.

`write_idle` gives each piece of an answer 60 seconds to be taken. The time starts
again with every piece, so a reader on a slow line still gets everything within the
overall limit for an answer (`write`), and it doesn't run while web is still
preparing the answer. A runtime test shows it with the rendered Caddyfile and
shorter times, over HTTP/1.1 and HTTP/2.

Since Caddy 2.11.8, `request_body` refuses a request whose `Content-Length`
is over its limit at once, with HTTP 413, before anything reads the body.
Caddy answers that 413 with its own short, self-contained page ("That is too
large to send", asking the person to go back and choose a smaller file),
drawn like the maintenance page above: inline styles from the shared design
tokens, no scripts or application assets, `Cache-Control: no-store` and the
same strict Content-Security-Policy, but no `Retry-After` and no automatic
reload. It names no route or limit, so the one page serves every route,
including the 6 MB default. A runtime test runs the pinned Caddy image with
the rendered Caddyfile and sends `Content-Length` headers just over each
view's limit (which Caddy must pass on) and just over each of Caddy's own
(which must get the 413 page), and a chunked body with no
`Content-Length` over the limit, which must get the same page. The official stock
Caddy image is used without third-party rate-limit modules; coarse and specific
administration-login limits are application middleware defined by the
[identity security policy](../architecture/spec.md#identity-and-session-security).

Local development binds an unprivileged HTTP port and uses localhost Google
OAuth redirect registration. TLS remains optional locally.

## Database connection sources

**Status: shipped in stewardship-v1.25.0 (#2111).** Before 1.25.0,
PostgreSQL ran with the stock image's `pg_hba.conf`, which accepts any login
with its password from any address, so a container that could read another
login's password could connect as that login. The backup worker reads
every login's password, the cluster superuser's included, because it
archives the credentials tree (see the
[backup guide](../../../guides/stewardship-backup.md#the-whole-trees-read-only-by-one-identity)).
Since 1.25.0, PostgreSQL accepts each login only from the container
network identity of the service that uses it, so a stolen password is
useless from anywhere else. The per-login passwords, `scram-sha-256`, the
grants and every login's [grant admission](#installer-idle-polling) stay as
they are; the source rules are a second, independent check in front of them.
The [dedicated off-site uploader](https://github.com/epiphany40223/parishkit/issues/235)
builds on these rules and has its own source.

### Logins and their sources

The logins are the closed inventory in `runtime_identities.py` plus the
operator superuser; nothing else may connect over TCP. The
[inspection login](#database-inspection-login) is outside that inventory:
it has no password and connects only through the socket.

| Login | Used by | Allowed source |
| --- | --- | --- |
| `pk_stewardship_web`, `pk_stewardship_download` | `web` (it holds both passwords by design) | `web`'s backend address |
| `pk_stewardship_worker` | `worker` (both processes) | `worker`'s backend address |
| `pk_stewardship_mail_dispatch` | `mail-dispatch` | its backend address |
| `pk_stewardship_scheduler` | `scheduler` | its backend address |
| `pk_stewardship_config_installer` | `config-installer` | its backend address |
| `pk_stewardship_credential_<target>` (one per target) | `credential-installer-<target>` | that installer's backend address |
| `pk_stewardship_bootstrap` | the `bootstrap` profile | the `bootstrap` network |
| `pk_stewardship_migration` | the `migration` profile (also LOCAL's seeder check step) | the `migration` network |
| `pk_stewardship_admin_recovery` | the `admin-recovery` profile | the `admin-recovery` network |
| `pk_stewardship_backup_worker` | the `backup-worker` profile | the `backup-worker` network |
| `pk_stewardship_backup_uploader` | the `backup-uploader` profile (the off-site uploader, #235) | the `backup-uploader` network |
| `pk_stewardship_operator` (superuser) | the `database-provision` profile (`database-roles`, `database-grants`) | the `database-provision` network; locally, the socket inside the PostgreSQL container |

**Superuser scope, narrowed from #2111.** The issue lists migration,
`database-roles`, backup and restore as superuser users. Only
`database-provision` keeps a TCP source for the operator: migration and the
backup worker connect as their own logins (rows above), and `pk-restore`,
the upgrade check and the runbook's commands reach the operator through the
socket by `docker exec`. No other profile may use the operator over TCP.

**`token-key-rotation`.** It is a `ServiceRole` and a planned profile
([replacing a stored key](../architecture/spec.md#replacing-a-stored-key),
[#3711](https://github.com/epiphany40223/parishkit/issues/3711)), but
`render_runtime` does not render it and it has no SQL login in
`database_identities()`, so it gets no rule today. When it is rendered it
gets its own login (an inventory and grant change in its own release) and
its own one-shot network like the rows above; the renderer refuses an
inventory login without a source, so it cannot ship without one.

Every rule names the deployment's one database (`postgres.name`), never
`all`, so no login reaches the `postgres` or template databases over TCP.

**Source identity.** Docker gives no per-container authentication, so the
source address is the identity, and the renderer makes it fixed:

- **Long-running services**, and the installers that are defined but
  [not started](#runtime-storage), keep the one `backend` network and get a
  fixed `ipv4_address` on it, as web and Caddy already have on `proxy`. The
  addresses are fixed offsets from the backend subnet's network address,
  computed by `RuntimeNetwork` (like `web(replica)`) and valid for every
  allowed prefix (/24 to /26): PostgreSQL, Valkey, web (one offset per
  replica), the configuration installer, worker, mail-dispatch, scheduler,
  then the credential installers in sorted target order, then LOCAL's
  `mailpit`, `fake-parishsoft` and seeder. The offsets start at 2, skipping
  the network address and the gateway at offset 1, and stay in the lower
  half of the subnet; the renderer refuses a `backend` member without one
  and an offset outside that half.
- **Dynamic addresses on `backend`.** Compose services all have fixed
  addresses, but any `docker run --network <project>_backend` without
  `--ip` still gets a dynamic one. While a fixed-address service is stopped,
  such a container could take its address (the service then cannot start)
  and with it that login's source. So the `backend` network's IPAM sets an
  `ip_range` of the upper half of the subnet: Docker allocates dynamic
  addresses only there, which no rule allows. Starting such a container
  needs host root (see [what source rules cannot stop](#what-source-rules-cannot-stop)).
  pk-local's seeder is the one such container today; it passes its own
  fixed address with `--ip`, and its web-identity steps never run two at
  once because every seed holds the seed lock and runs its steps in turn
  ([seeder phases](../local-environment/spec.md#seeder-phases-and-identities)).
- **One-shot profiles** (`bootstrap`, `migration`, `admin-recovery`,
  `database-provision`, `backup-worker`, `backup-uploader`) leave `backend`. Each gets its own
  internal network with a small fixed subnet, joined only by that profile
  and PostgreSQL. A one-shot is started with `docker compose run`,
  sometimes twice at once (a cron backup during an upgrade's backup), so
  one fixed address would make the second container fail to start; a range
  does not. Each network is a /28 whose IPAM sets the gateway at offset 1,
  PostgreSQL's fixed address at offset 2, and an `ip_range` of the upper
  /29 (offsets 8 to 15) for the profile's containers. The rule allows the
  profile's login from that /29 only, so the gateway, which an internal
  bridge network still places on the host's bridge interface, is never an
  allowed source. The implementation verifies the gateway placement and
  the `ip_range` allocation on the Docker Engine version Production runs.
  The subnets are /28 slices, in a fixed order, of one new `runtime_network`
  block (`offline`, default `172.29.242.0/24`, a /24 or /25 so it holds
  every profile's slice, private and disjoint from `backend` and `proxy`
  like them). None of these profiles uses Valkey or
  another backend service. Since the off-site uploader's contract release
  ([#235](https://github.com/epiphany40223/parishkit/issues/235)) the backup
  worker is on its own network alone, with no route out (the
  `backup-uploader` profile alone joins `application-egress` among them),
  and every upgrade proves it on the real Docker Engine before anything
  stops (backup runbook,
  [No route out for the backup profile](../../../guides/stewardship-backup-runbook.md#no-route-out-for-the-backup-profile)).
  A side effect is that the backup worker, which reads the Valkey ACL, can
  no longer reach Valkey.
- **No spoofing.** A container can claim another address only by changing
  its interface (`NET_ADMIN`) or crafting packets (`NET_RAW`). Every
  container on `backend` or a one-shot network already drops all
  capabilities; the renderer test makes that, and no `network_mode: host`,
  an invariant.

**The rules.** One rule per login and source, `host` with
`scram-sha-256` (the backend is an internal network without TLS; adding
`hostssl` is a separate decision), then a final `host all all all reject`. The
socket gets `local all pk_stewardship_operator trust`, then
`local "<postgres.name>" pk_stewardship_inspect trust` for the
[inspection login](#database-inspection-login) (its one database only),
then `local all all reject`: the socket lives on a mode-0700 tmpfs inside the
PostgreSQL container, so only `docker exec` (host root) reaches it, which is
how the upgrade check, `pk-restore`, the operations scripts and the
runbook's `ALTER ROLE` commands already connect. The socket rule names `all`
databases, not the deployment's, because first-time setup needs the
`postgres` database: the stock entrypoint passes the command's `-c` options,
`hba_file` included, to its temporary init server, then connects as the
operator over the socket to the `postgres` database to check for and create
`POSTGRES_DB`. That happens on every empty store: a fresh install, a
`pk-restore` onto an empty store, a pk-local reset and CI's operational
Compose job. Only the operator, and only through the socket, gets that. The stock file's in-container
`127.0.0.1` trust lines are dropped; nothing uses them. The rules carry no
`trust` over TCP and no `md5`.

**Generation and installation.** The renderer builds the file from the same
topology that renders Compose (`runtime_topology.py`), so a service, login or
address cannot change in one and not the other. Provisioning and
`retarget-image` write it beside the rendered Compose documents, owner-only
and readable by the PostgreSQL UID, in its own directory. PostgreSQL mounts
that directory read-only and starts with `-c hba_file=<mounted path>`. The
directory, not the file, is mounted so a renamed-in replacement is seen
without recreating PostgreSQL, the same reason rotating credentials use
directory mounts. The stock `pg_hba.conf` inside the data directory is never
edited, which is what keeps rollback simple.

**When PostgreSQL reads the rules.** PostgreSQL reads `hba_file` only when
it starts and when it reloads its configuration (SIGHUP); a new file on
disk changes nothing until then, and a reload that finds an invalid file
logs the error and keeps the previous rules. So the scripted upgrade, after
step 3's `retarget-image` writes the file, requires `pg_hba_file_rules` to
report no error row and then runs `SELECT pg_reload_conf()` as the operator
over the socket by `docker exec`. When the retarget also changed
PostgreSQL's command (the first rollout), the recreated container reads
the new file when it starts instead. The LOCAL fake-clock override
swaps only PostgreSQL's image and keeps the mount and the command.

`pg_reload_conf()` only signals the postmaster and returns before the
reload happens, so the upgrade then waits, bounded, for the reload to take
effect: it reads PostgreSQL's own `clock_timestamp()` just before it sends
the reload, after the retarget wrote the file, and polls about once a second
until `pg_conf_load_time()` is later than that moment, for at most 30
seconds. Both times come from PostgreSQL's clock, with microsecond
precision, so LOCAL's fake clock shifts them alike; the file's
`pg_stat_file` modification time would come from the writer's clock and has
whole-second precision, so it is not used. A timeout stops the run (see the hba check below) and, per
[PS-R-014](../../process-safety/spec.md#limits-stopping-and-reaping), writes one persistent line to the upgrade log with
what timed out (the wait for the hba reload), the limit (30 seconds) and the
elapsed seconds; a wait that succeeds logs its elapsed seconds too. Both
conditions are needed: `pg_conf_load_time()` advances even when the hba part
of a reload fails and the old rules stay, so only the pairing with "no error
row" proves the rules in force were loaded from this file. Before it reloads,
the upgrade runs the same check against no moment at all, so a file that is
not the rendering or does not parse stops the run without a reload.

### Checks, rollout and rollback

**Drift.** `pg_hba_file_rules` and a digest describe the file on disk, not
the rules in memory, and the upgrade check (step 1) runs against the
PostgreSQL that is still running the previous release, before the retarget.
So the hba conditions must not be part of that check's `t`/`f` answer: on the
first rollout the old PostgreSQL has no `hba_file`, and on a later release
that changes the rendered file the old mounted file differs from the new
rendering, so either would refuse a correct run at step 1, and an `f` at
step 4 runs migrations and grants, which cannot fix hba drift. The upgrade
check keeps only what can hold before the reload (the database, extension
and identity checks).

The hba conditions are their own **hba check**, a read-only query that
the target image renders (`pk-stewardship hba-check`, which, like
`upgrade-check`, opens no database and re-renders the file from the
provisioning record as `retarget-image` does) and that answers `t` or the
name of the first failed condition. `stewardship-upgrade-host.sh` runs it
once before the reload, when only the load may still be pending, and again
after step 3's reload (or, when the first
rollout or the full stop recreated PostgreSQL, after that restart) and
before step 4, as the operator over the socket. It requires that
`SHOW hba_file` is the mounted path, that the mounted file's digest matches
the rendered one, that `pg_hba_file_rules` reports no error row (so the
last load did not keep older rules), and that `pg_conf_load_time()` is later
than the moment the upgrade read just before its reload (after the bounded
wait above), so the rules in force were loaded from this file. A failure stops the
run before step 4 with the maintenance page still up, names the failed
condition, and leaves the fixed-forward or rollback decision to the operator.
This is still indirect; only `database-sources` below proves which rules are
in force. Online services need no new
check: a refused source fails their database wait at once (a `pg_hba`
refusal is not on the "not available yet" list in
[online service startup](#online-service-startup)), as `database_unavailable`.

**Source check.** A new `pk-stewardship database-sources` command proves
the matrix on a host without any password. PostgreSQL decides `pg_hba`
before it asks for a password, so a connection attempt with no password
ends either with the server asking for one (the source is allowed for that
login, which libpq reports as `fe_sendauth: no password supplied`) or with
the server's refusal (SQLSTATE `28000`). Because the file ends in an
explicit `host all all all reject`, every refusal matches a line, so the
server's message is `pg_hba.conf rejects connection for host ...`, never
`no pg_hba.conf entry`; both are `28000`. libpq reports a failed
connection without its SQLSTATE (as
[online service startup](#online-service-startup) also relies on), so the
command classifies by those two messages, which only this refusal and
libpq's own password prompt produce; any other answer is reported as
unknown and fails the check. Each probe forces an empty password: it
clears every `PG*` variable (no `PGPASSWORD`, `PGPASSFILE` or `PGSERVICE`)
and points libpq's password file at an empty file, so a mounted password
can never turn a probe into a real sign-in; a connection that succeeds
anyway was accepted without a password and is a security failure. The
command tries every login from where it runs and prints, per login,
`allowed` or `refused` with the source address (the local address the
kernel routes to PostgreSQL from) and the service, then compares with the
rendered matrix and exits non-zero on any difference. The expected row is
the logins the service's own document holds, from the same function the
renderer derives that service's rules from. The scripted upgrade runs it by
`docker exec` in every running service and by `compose run` in each other
service with a profile, one-shot or [not started](#runtime-storage), after
step 6 starts the services; restores, drills and pk-local run the same check.
A login allowed from a source the matrix does not list is reported as a
security failure; the operator decides between a fix-forward release and the
rollback below.

**Tests (CI and pk-local).** Unit tests, with no PostgreSQL, cover the
renderer: every login in the inventory has exactly its sources, there is one
final reject and no TCP `trust`, the operator is reachable over TCP only from
`database-provision`, addresses are unique and inside their subnets, every
member of `backend` has a fixed address and drops all capabilities, and the
Production file is pinned by the golden-file test with the Compose document.
The operational Compose job (`test_operational_compose.py`, real Docker)
runs `database-sources` after its bootstrap, and adds the negative cases:
from `worker` with web's password, and from `backup-worker` with the
operator's, the connection fails with SQLSTATE `28000` and
`pg_hba.conf rejects connection`. The
PostgreSQL test shards keep the stock rules, because they test SQL, not the
network. pk-local renders the same rules; its only difference is the
seeder's fixed address, allowed for the web and download logins and only in
LOCAL, because the seeder's web-identity steps start with `docker run` from
web's definition while web runs
([seeder phases](../local-environment/spec.md#seeder-phases-and-identities));
the seeder passes that address with `--ip`.

**Rollout.** The change ships alone, in a release with no migration. Its
one grant change is the [inspection login](#database-inspection-login)
(#2148), which the previous release's upgrade check does not look at, so
the application-only
[rollback](../../../guides/stewardship-deployment-runbook.md#rollback) stays
available. Because of that grant change the upgrade check answers `f`, so
the upgrade runs as a schema change (`STEWARDSHIP_SCHEMA_CHANGE=1`,
pk-local's `deploy --schema-change`) and step 4 runs `database-grants`.
`retarget-image` renders the new topology: fixed `backend`
addresses, the `backend` network's new `ip_range`, the one-shot networks
and PostgreSQL's changed command. Compose cannot apply that to a running
project: it can neither recreate a network that a running container is on
(it fails with "active endpoints" and leaves the service it was starting
removed) nor attach a stopped container to the recreated network, so the
containers must be removed, not only stopped. That one upgrade therefore
needs a full stop, and `stewardship-upgrade-host.sh` owns it, right after
step 3 (the retarget and any fake-clock image builds) and before step 4.
It compares the retargeted Compose file with what Docker runs: for every
rendered network that already exists, its `internal` flag and, where the
file renders its address block, its subnet, its `ip_range` and (when
rendered) its gateway, since Docker reports the subnet and gateway it chose
for a network that renders none; the set of networks the running
PostgreSQL container is on; and that container's command, since a changed
PostgreSQL setting (such as `max_locks_per_transaction`,
[#2625](https://github.com/epiphany40223/parishkit/issues/2625)) takes
effect only in a recreated container and nothing else in the upgrade
recreates PostgreSQL. Any difference, or a PostgreSQL that is not
running, triggers the full stop. It refuses, stopping nothing and naming
them, while a one-off container of the project is unfinished (running,
paused or restarting: a cron backup), so a backup is never killed
mid-copy, and checks again before it removes any network. Otherwise it stops PostgreSQL and
Valkey through Compose (for their stop grace periods), stops every other
service's container except Caddy's, removes all of these and every finished
one-off container, never a volume (every data path is a bind mount), removes every network of the project
Caddy is not on (read from Caddy's own container, so a stopped Caddy keeps
its networks too), starts PostgreSQL and Valkey on the rendered networks,
and compares again, which must find no difference. The inspections it
compares go to files, never to a command line. Any failure stops the run
with the maintenance page up, and the run is safe to repeat: a repeat
finds web down and, when PostgreSQL is stopped, removed or on other
networks than the file the earlier run retargeted renders, finishes the
full stop before its step 1 needs PostgreSQL, so step 1's check and backup
(and a rollback's check, which would otherwise point at a database
restore) see a running database. The hba check runs on the recreated PostgreSQL, then step 4 (the
upgrade check, `pg_trgm`, the migration, which finds nothing to apply, and
`database-grants`, which creates the inspection login) runs against it, and step 6 starts the other
services and runs the source check. Caddy stays up throughout: it is only
on `ingress` and `proxy`, which do not change, and it keeps serving the
maintenance page. The stop adds a minute or two inside the maintenance
window (PostgreSQL's shutdown and start). Later upgrades find nothing to
change and skip it, unless PostgreSQL's image moves
([Production upgrades](#production-upgrades), *Service images*). The
off-site copy and cron backups need no change; a cron backup that starts
during the stop fails as it would in any upgrade's offline phase. The
runbook's
[database connection sources](../../../guides/stewardship-deployment-runbook.md#database-connection-sources-2111)
section says how to tell success from failure.

**Waiting for one-off containers**
([#3129](https://github.com/epiphany40223/parishkit/issues/3129)). Cron starts
two one-off containers every five minutes (the backup request and the off-site
uploader), and the full stop comes with web already down, so a refusal there
keeps the site down until somebody repeats the run. The upgrade's host half
therefore waits before each full stop, after step 3 and when it finishes an
earlier run's:

- It waits up to two minutes for every unfinished one-off container of the
  project to end, and says once which it waits for. "Unfinished" includes one
  that is only created, since `docker compose run` is about to start it. An
  expired wait is logged with what, the limit and the elapsed time. The full
  stop is tried even then, since it looks for itself.
- A full stop that fails because a one-off container ran, started or ended
  meanwhile is tried again after another wait, three times in all: one ran at
  either look, one removed itself before the script removed the containers,
  or one had joined a network the script removes. (A failed stop of the other
  containers is tried again as well.) A container that
  outlived the wait and still runs ends the run at once. No other failure
  is tried again (a PostgreSQL that does not start, a layout that still
  differs, any expired limit), because it would fail again with web down.
- No try starts later than five minutes after the first was due, which the
  waits count toward. So web is down at most five minutes longer than one full
  stop takes, plus one unanswered question to Docker if Docker itself hangs.
- A one-off container that runs is never stopped, killed or removed to make
  way: it may be a backup or an upload. The full stop's first look takes one
  that is only created for finished, and it may start right after
  ([#3132](https://github.com/epiphany40223/parishkit/issues/3132)). So the
  full stop, `pk-restore`'s included, names one-off containers only when it
  removes the containers, never when it stops them. Docker refuses to remove
  one that runs, and the second look then finds it and refuses. One that has
  not started by then is removed before its job began; cron's next run does
  that job.
- When a container does not end, the refusal says that the site is down, how
  long a backup or an upload may take, how to see whether it still works, and
  to repeat the run with the same digest once it has ended. The runbook's
  [a one-off container that does not end](../../../guides/stewardship-deployment-runbook.md#a-one-off-container-that-does-not-end)
  section says what to do about one that really hangs.

An upgrade that needs no full stop, a moved Valkey included, does none of this.

`pk-restore` runs the same comparison and full stop (one block of shell
shared with the upgrade, kept identical by a test; the waiting above is the
upgrade's alone, because a restore refuses before it stops anything while the
backup cron jobs are enabled) in its step 7, right
after `retarget-image` and the pull and before `revoke-automation-sessions`
and `restore-begin` need the `admin-recovery` network: a set rendered
before this change (whose step 5 or running deployment started PostgreSQL
on the old networks), or a restore with an image from before it, gets
PostgreSQL and Valkey recreated on the rendered networks first. Recreated
or not, since `retarget-image` may have rewritten the rules, it then runs
the upgrade's reload and hba check (a second shared block, also kept
identical by that test): the hba check must answer `t` before any one-off
connects, and a failure stops the restore in step 7. After web's health
check it runs the hba check again and the source check from web and from
`admin-recovery` (a drill starts nothing else): the probes alone cannot
tell the rendered method from another, which the hba check's digest of the
rendered file proves. An image whose rendering has no rules (one from
before this change) runs neither. A difference fails the run with web
still up, and the Restore review waits for a fix.
The local laptop environment's `deploy` and `deploy --rollback` run the
upgrade's host half, full stop included. Its `reset`, and a
`snapshot restore` of a snapshot taken on another image, remove the
containers and networks (never a volume) before they put the snapshot's
root back, since a snapshot taken before this change renders the old
networks. A `snapshot restore` of a snapshot taken on the running image
only stops the services and recreates them: the same image renders the
same networks. Once pk-local runs the new topology, only a checkout with
this change may deploy, roll back, reset or restore it (the local
environment's [operator script](../local-environment/spec.md#operator-script)
says why).

**Rollback.** Under the
fail-forward policy a wrong rule is
fixed in a new release. A service whose own login is refused cannot start,
so if the site is down the operator runs the scripted rollback, from a
checkout of **this** release or later, never of the previous one: the
upload of the host half comes from the invoking checkout, and only this
release's host half has the full stop. The previous image's
`retarget-image` renders Compose without `hba_file` and with the old
networks, so the comparison above differs again (the `backend` network
loses its `ip_range` and PostgreSQL its one-shot networks), and the same
full stop removes the containers and the one-shot networks and starts
PostgreSQL on the untouched stock file in its data directory, with the
services on dynamic addresses again. The rollback therefore needs the same
full stop, in the same place (after step 3). The previous release's own
tooling cannot do it: its step 6 `up web` fails with "active endpoints"
while PostgreSQL runs, leaving web removed and the maintenance page up, and
a PostgreSQL left running would keep the new rules, which refuse the old
release's services on their dynamic addresses. An operator who used it by
mistake repeats the rollback from this release's checkout, which finds and
finishes the partly changed project. Because the full stop recreates
`backend` from the previous rendering, the previous release never runs on a
network with the `ip_range`, so the `backend` network keeps its `ip_range`
(decision 12's fallback is not needed). Nothing in the database changed, so
no restore is ever needed; a test on real Docker renders the Production
topology, runs the shared block for a rollout and then a rollback, and
proves that the rows, Caddy's container and the stock rules come back
unchanged. The new `runtime_network.offline` field is written to the
provisioning record (and to the service documents) only when the
deployment YAML sets it to a block other than the default, so the previous
release's `retarget-image` accepts the record; the implementation proves
this with the previous release's image before the release ships.

### What source rules cannot stop

- A compromised container acting as its own login: the grants and
  admissions limit that, not `pg_hba`. Web keeps both web and download.
- Valkey: it has no source-address rule. Each online service still mounts
  only its own Valkey password, and after this change the backup worker,
  which reads them all, has no route to Valkey.
- Anyone with host root or `docker exec`: the socket's operator `trust` and
  every container are theirs already. That includes starting a container on
  `backend` with another service's fixed address (`--ip`) while that
  service is stopped.
- Reading data in transit on `backend`: there is no TLS on the internal
  network.
- Sessions already open when the rules change: PostgreSQL applies
  `pg_hba` only when a session starts (the rollout recreates everything).
- The backup worker still holds every password in its archive; it can no
  longer use them from its network, but whatever reads a backup set's
  plaintext could. Sets are sealed to an off-host key, which is unchanged.
- The checked-in development Compose file, which uses one login, is out of
  scope.

## Database inspection login

**Status: shipped in stewardship-v1.25.0 (#2148).** Read-only inspection of Production (counts,
mail-queue checks, pre- and post-deploy checks) uses
`pk_stewardship_inspect` through the `tools/stewardship-ops/pk-inspect` host
wrapper, never the operator superuser, whose `READ ONLY` transaction one
statement can lift. The login holds no table write privilege, so a mistaken
or pasted statement fails in PostgreSQL itself. Its definition is
`inspect_login.py`.

- **Attributes.** `LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS NOCREATEDB
  NOCREATEROLE NOREPLICATION`, connection limit 3 (counted in the
  [database connection limits](#database-connection-limits), so kept small), the deployment's provisioning marker, and **no password**: every
  TCP rule is `scram-sha-256`, so it can never sign in over TCP, whatever
  the rules say. It connects only through the PostgreSQL container's
  socket, which needs `docker exec` (host root). The stock rules trust the
  socket for every login; the [source rules](#logins-and-their-sources) add
  one socket line for it.
- **Settings.** `default_transaction_read_only = on`,
  `search_path = pg_catalog, public`, `statement_timeout = 5min`,
  `lock_timeout = 5s` (an inspection gives up rather than queue behind, and
  so block, an upgrade's locks), `idle_in_transaction_session_timeout =
  10min` and `idle_session_timeout = 60min` (a forgotten terminal frees its
  connection). These are defaults a session can lift, and, as every
  PostgreSQL login may, the login can change its own password and role
  settings (`ALTER ROLE` on itself), which lasts beyond the session; lifting
  the read-only default still leaves every table write refused by the
  grants.
- **Authority.** `CONNECT` (no `TEMP`), `USAGE` on `public`, SELECT as
  below, and one membership, `pg_read_all_stats` `WITH INHERIT TRUE, SET
  FALSE`, for `pg_stat_activity` and the statistics views. `SET ROLE` and
  `SET SESSION AUTHORIZATION` are refused. No sequence privilege, no
  `EXECUTE` on any SECURITY DEFINER routine, and none of the isolation drift
  every login is refused for.
- **What it reads.** SELECT on every relation in `public`, decided from the
  live catalog each time `database-grants` runs, except credential material:
  Django's session table, OAuth tokens, every table under row-level security
  (the credential handoff tables), and named columns (password and secret
  fields, the Django session key in the portal and Family session records,
  the automation secret's digest, Family code and link ciphertexts and
  verifiers, sealed link substitutions, setup exchange ciphertexts). A table
  with an excluded column gets column grants on the rest. A view reads
  with its owner's privileges, so a view or materialized view that reads an
  excluded table or column, a hidden view or a SECURITY DEFINER routine gets
  no grant, and neither does any view over a table with excluded columns
  unless it is listed as reviewed (`REVIEWED_VIEWS`): PostgreSQL records a
  whole-row reference such as `to_jsonb(t)` beside a named column as that
  column alone, so the catalog cannot rule it out. A change to a reviewed
  view's definition needs the same review. Partitions and inheritance
  children of such tables are hidden too. Everything else is readable, names
  and email addresses included. A PostgreSQL test fails when a column whose
  name looks like credential material is neither excluded nor reviewed.
- **Provisioning.** The migration login cannot create roles, so the operator
  does, with no migration: `database-roles` creates the login (it must exist
  before a [restore](#restore) loads a dump that carries its grants) and
  `database-grants` creates it where it is missing (an existing deployment's
  first upgrade with it) and grants it. An existing login that differs in any
  attribute, password, setting, membership or write or other-schema grant is
  refused, never repaired, as for every other login. A SELECT the catalog
  rule no longer gives (a granted view replaced to read a secret, a table put
  under row-level security, a newly excluded column) is revoked by
  `database-grants`, since that only narrows what the login reads; no
  migration has to name a login that may not exist. The [upgrade check](#production-upgrades)
  also requires the login and exactly its grants, so the first upgrade that
  carries it answers `f` and runs `database-grants`. A restore of a set from
  before it leaves the login without grants until `database-grants` runs.
- **Wrapper.** `pk-inspect [psql options]` runs `docker exec` into the
  project's PostgreSQL container (`PK_INSPECT_PROJECT`, default
  `stewardship`, pk-local's `parishkit-local`, or `PK_INSPECT_CONTAINER`)
  and opens `psql -X` as the login on the container's `POSTGRES_DB`. The
  connection options come after the caller's, so they are the ones psql
  uses; `--`, after which psql would take them from positional arguments,
  is refused. It also passes `PGOPTIONS` with
  `-c default_transaction_read_only=on` last (after any `PGOPTIONS` the
  caller sets, which is kept), so every session starts read-only even if
  the login's own read-only default was reset (#2291).

**What it does not stop.** It is a guard against mistakes, not a write
boundary, and not a guard against host root (#2291): inside `psql`,
`\connect` to the operator still works through the socket's operator
`trust`, and anyone with `docker exec` holds every login already.
`pg_read_all_stats` shows other sessions' current statement text, and
Django binds parameters on the client, so a statement running at that
moment can show a literal value (a code being checked, for example). Like
any login it can hold `ACCESS SHARE` locks, `LISTEN` and `NOTIFY`, and take
advisory locks: never take the application's own keys (the backup,
installer and review locks and the download slots), which would block that
work until the session ends; its timeouts are only defaults a session can
lift. With the read-only default lifted it can also create large objects
(`PUBLIC` may run `lo_create`). These functions stay executable by
`PUBLIC`: revoking them would mean re-granting them to every service that
uses them, which is more invasive than the mistakes it would prevent.

An object the login owns is the ownership drift every login is refused for,
so the next `database-grants` (and `database-roles`) refuses and the
[upgrade check](#production-upgrades) does not answer `t` until the operator
removes it. Both name the cause instead of only "differs from initial
provisioning": what the login owns, per database and kind, how many, and the
documented clean-up, which drops only the login's own large objects
(`inspect_login.ownership_cause`). The upgrade check answers that sentence
in place of `f`, and the scripted upgrade refuses it before anything stops.
Any other difference, such as a password or setting the login gave itself,
keeps the generic refusal, which points to recreating the login. Both steps
are in the
[deployment runbook](../../../guides/stewardship-deployment-runbook.md#clean-up-when-the-inspection-login-owns-objects).

The operations scripts that only read, `predeploy-check.sh` and
`send-monitor.sh`, sign in as this login over ssh (`ops_psql` in
`tools/stewardship-ops/lib.sh`,
[#3805](https://github.com/epiphany40223/parishkit/issues/3805)).
`send-report.sh` keeps the operator: its report begins with a temporary
view, and the login holds no `TEMP`. A PostgreSQL test runs both scripts'
queries as the login.

## Startup and upgrades

Documented first deployment order is:

1. Create operator-owned config/credential/volume locations.
2. Start PostgreSQL/Valkey and verify health.
3. Run the pre-migration phase of `pk-stewardship bootstrap` through the
   [offline bootstrap profile](#offline-bootstrap-profile) if not restoring;
   it creates/validates deployment configuration, the minimal initial-Admin
   Stewardship YAML authority, installer handoff keys, Django signing/general-
   encryption keyring, Family-code MAC keyring, and email-link sealed-box
   public/private keyring, and the `/metrics` bearer credential without
   requiring application tables. Provisioning is
   idempotent, owner-only, and never overwrites a nonmatching existing keyring.
4. Run `pk-stewardship migrate` as a one-shot container, then let bootstrap
   validate the migrated empty database and import the initial applied YAML
   snapshot/Admin marker.
5. Start web/worker/scheduler/installers/proxy.
6. Complete the first-Admin wizard.

### Online service startup

This section is about PostgreSQL. The web service does not wait for Valkey: it
starts without it, with
[some sign-ins closed](../architecture/spec.md#family-credential-security).

Every online service's refusal is one ERROR `startup_rejected` line whose
`failure_kind` names the kind of check that refused (for example
`database_unavailable` or `configuration_unavailable`), never exception text;
the detail reaches the log only with debug logging on. The web service is the
exception: a Gunicorn worker that fails admission is wrapped as a
configuration failure, so web reports `configuration_unavailable` whatever
the worker's cause.

The rendered topology has no start ordering, so after a host reboot (and
possibly under load after a deploy or a restore) services can start while
PostgreSQL is still starting or too busy to answer (#453). Each online
service therefore waits for its database for about 60 seconds in all, with a
short growing pause between attempts and no ERROR while it waits: first for
its own login to connect and answer `SELECT 1`, then, within the same budget,
through its SQL admission. It waits only while the failure is on a closed
list meaning "not available yet": no server reply (refused, unreachable, not
yet resolvable or timed out), or the server's reply that it is starting up,
shutting down, restarting or out of connection slots (SQLSTATE `53300`
only; disk full or out of memory refuse). libpq gives a failed
connection no SQLSTATE, so the reply text decides, and any text not on the
list (a wrong password, a missing role or database, or a reply in another
language) is refused at once. A waiting service holds the online startup
lease, so offline work still cannot start meanwhile. The first pause logs
one INFO `startup_waiting` line per process (`startup_database_wait`, its
limit and the seconds already spent), never one per retry, so a slow start is
visible without debug logging (#541). When the database then answers, an INFO
`startup_wait_ended` line gives the seconds waited. (With a `reason`, the same
two lines are the scheduler's
[wait for a new site's setup](../background-processing/spec.md#durable-scheduling-and-task-execution).)
A wait that runs out logs an ERROR `task_timed_out` (`startup_database_wait`,
its limit and the elapsed seconds), then the refusal. A wrong password and a database that
stays down therefore both end as `failure_kind` `database_unavailable`; the
preceding `task_timed_out` line is what marks the database that stayed down.
The connection wait comes before the service's cheaper mount and credential
checks, so such a problem met while the database is also down reports
`database_unavailable` after about 60 seconds, and the problem itself only
once the database answers.
The wait closes the reboot race; for the burst of starts after a deploy or a
restore it is a partial mitigation, since a database that becomes too busy
after admission is not covered.

### Setup credential pickup

Setup finishes with no server step
([#2228](https://github.com/epiphany40223/parishkit/issues/2228)). The
consumers of setup's provider credentials pick them up and acknowledge them
themselves, by the same mechanism that already acknowledges a key replaced
from the web after setup:

1. **Mounts from the start.** `provision-runtime` renders `worker` and
   `mail-dispatch` identically in `compose-initial.json`, `compose.json` and
   `compose-slack.json`: the same per-service configuration document and the
   same read-only target directory mounts
   ([runtime storage](#runtime-storage)). The `initial` provider mode stops
   removing the ParishSoft, Google Workspace and Slack credentials from these
   services. Before setup the directories hold no working credential, so a
   consumer admits with a missing ParishSoft or Google Workspace file in its
   mounted directory, the credential absent from its loaded receipts, only on
   the bootstrap evidence background admission already checks: an active
   configuration in Testing, no restore review, no current campaign and a
   bootstrap validation schema. ParishSoft and Google Workspace are not added
   to the always-optional credentials (Slack): outside that evidence, in
   admission and in the receipt inventory alike, a configured deployment still
   refuses a consumer whose credential is missing. A process admitted through
   this exception records that it was.
2. **Acknowledgement in place.** Each consumer's idle pass, between tasks and
   every 30 seconds, finds the `awaiting_ack` requests that name it as a
   required consumer. When the bytes it reads from its own mount match the
   request's installed fingerprint, it first parses them as its re-admission
   will (for ParishSoft, the same source-credential check admission runs) and
   refuses to acknowledge bytes that would fail it; then it records the
   acknowledgement through its own SQL login, under the same SQL guard as the
   operator command, and republishes its loaded receipts. A setup request and
   a later key replacement are acknowledged the same way. The web process,
   the installers and the scheduler never acknowledge for a consumer, and no
   acknowledgement is recorded for bytes the consumer has not read itself. A
   read or parse failure is handled per request: the pass logs it as below
   and keeps serving.
3. **Re-admission after the configured marker.** A process admitted through
   the bootstrap exception skipped the tasks that need its missing credential
   (the worker's ParishSoft refresh and publication tasks; mail-dispatch
   registers only setup mail). Only such a process, once its idle pass sees
   the configured marker (as the end of the bootstrap evidence above, which
   the marker's own transaction ends by activating the parish's
   configuration; the mail-dispatch login cannot read the marker itself),
   has the service's runtime supervisor stop taking
   new messages, drain every consumer process in the container, log one INFO
   `consumer_readmission` line (reason `setup_completed`) and exit with status
   0. A missing Slack file never triggers this. Compose's
   `restart: unless-stopped`, which every online service has in Production
   and LOCAL, starts the same container again: its mounts are unchanged and
   now hold the installed files, so the fresh process admits with every
   credential and registers its full handler set. This happens once per
   deployment; a consumer admitted with its credentials never exits for this
   reason. The exit waits for the setup finalization task to commit, since
   the pass runs only between messages. The development profile renders no
   restart policy, so there the process does not exit; restart it by hand
   after setup.
4. **Cancellation and expiry.** When the installers roll an unfinished setup
   back, the directory mounts show the removal, so no consumer needs
   recreating before another attempt, and the pass drops that target from
   the receipts it publishes. The SQL guard already refuses an
   acknowledgement after the request's expiry.

No application container gains the Docker socket, a host path or any power
over another service: a consumer restarts only itself, by exiting, and the
restart is Compose's own policy. Each credential stays mounted read-only only
into the services that consume it, and the handoff private keys stay outside
the mounted directories.

**Failure stays visible.** A consumer that cannot read or parse its mounted
file, or reads bytes that do not match a request that names it 10 minutes
after the installation, logs `installer_request_failed` at ERROR with
`failure_kind` `credential_pickup_overdue`, at most hourly per request in each
process, and Finishing setup says the step is taking longer than expected
([admin portal](../admin-portal/spec.md#bootstrap-and-first-admin-wizard)). A
consumer that fails re-admission logs its ordinary `startup_rejected` line and
Compose keeps restarting it, as for any other startup refusal. The request's
own expiry still restores the previous state, and the
[runtime guide's fallback](../../../guides/stewardship-runtime.md#first-database-and-application-startup)
(recreate the consumers and run `acknowledge-credential` inside them) still
works and is the only path for a credential with an individually overridden
path, which keeps a single-file mount.

### Installer idle polling

The configuration installer and the credential installers
[that run](#runtime-storage) are idle almost all the time, so their loops are built to cost little while idle (#639; the
measurement is in
[#629](https://github.com/epiphany40223/parishkit/issues/629)).

- **Wakes and health.** Each loop wakes every 2 seconds and publishes its
  health heartbeat on every wake, however long ago its last full pass ran.
  The container probe's 90-second limit therefore still means "the loop has
  stopped", and a pass that hangs still turns the container unhealthy.
- **One connection.** A loop keeps its database connection open between
  passes. The connection budget already reserves it: each installer login's
  connection limit is 2 (the default `rollout_overlap`), and the
  [database connection limits](#database-connection-limits) count it.
  The second slot stays free for the process's private timeout-log
  connection. If an old container's backend has not yet ended when its
  replacement connects, both slots are used: a timeout entry written then
  cannot open its private connection, loses its durable copy, and is kept
  only in the process log, as for any
  [entry that cannot be written](#observability-and-health). That window is
  short and the installers' passes rarely log timeouts. Each
  wake first drops a kept connection that no longer answers (one
  `SELECT 1`), so after a PostgreSQL restart the wake reconnects quietly
  instead of logging a failure. Any failure also closes the connection, and
  the next wake reconnects. A failed pass is retried in full after the usual
  failure backoff (doubling from 2 seconds, at most 60 seconds).
- **Cheap work check.** On each wake a credential installer first runs one
  cheap check that takes no lock: whether its target has a pending
  replacement request or an interrupted replacement journal and, for the
  setup targets, whether a setup exchange awaits a reply (ParishSoft and
  Google Workspace), a Slack test is queued or sending (Slack), a backup
  "Test access" check is waiting (Google Workspace), or a frozen setup
  attempt awaits an initial installation not yet recorded for this target
  (all three). The relay checks can match an exchange that is no longer
  live, because the live proof needs the work-order lock; such a row lasts
  only until its setup attempt ends and keeps the loop at its 2-second pace
  meanwhile. When it finds work,
  the full pass runs on that wake. Otherwise the full pass runs only after
  an idle gap that doubles after each pass that finds nothing, from
  2 seconds up to 30 seconds, and drops back to 2 seconds after a pass that
  does work. The configuration installer has no such check: its idle pass is
  already two small reads, so it keeps a full pass on every wake.
- **The global lock.** The setup steps of the ParishSoft, Google Workspace
  and Slack installers make the same cheap read before joining the
  [work-order lock](../architecture/spec.md#work-order-lock-scope), and skip
  the lock when there is nothing to do. An installer past setup never takes
  that lock while idle.
- **Latency.** Everything that setup and the Admin portal wait on (setup
  relays, Slack tests, initial installation, key replacements and backup
  access checks) is seen by the cheap check, so it starts on the next wake,
  within 2 seconds, as before: the change adds no wait that a person sees.
  Only work the check cannot see would wait for the idle gap, at most
  30 seconds after the previous full pass, and the check covers every queue
  the full pass serves.
- **Grant admission.** Every queue operation still checks the actual login:
  the exact role, still able to log in and not past its `VALID UNTIL`, with
  no superuser, bypass, membership or schema-create authority. The same
  identity check, which every runtime login's admission runs and not only
  the installers' (online services, download, offline profiles and
  backup), also refuses another role's membership in the login, an object
  of any kind that the login owns, foreign-data wrapper or server
  `USAGE` (#389), and a `SET` or `ALTER SYSTEM` parameter privilege granted
  to the login, to `PUBLIC` or to a role the login belongs to (#845; `SET`
  on `session_replication_role` would skip the row guards), and its
  refusal names the checks that failed. The backup
  login also has its grants compared, as far as `pg_read_all_data` leaves
  anything to compare, as the
  [backup guide](../../../guides/stewardship-backup.md#the-whole-trees-read-only-by-one-identity)
  describes. PostgreSQL
  checks the login attribute only when a session starts, and `VALID UNTIL`
  only when it authenticates a password, so this check is what makes the
  installer's own code stop on a kept connection once its login is
  disabled or expired. The full grant
  inspection reads the whole catalog, so a credential installer runs it at
  startup, on every new connection (including each reconnect), when the
  login's role is not the one it last admitted, and otherwise again each
  time 5 minutes have passed since the last one. The cheap check admits
  first, so the interval holds even while full passes are backed off. A
  refused inspection is never remembered: every later call inspects again.
- **The admission window.** An excess grant made on a live database can
  therefore go unnoticed for at most 5 minutes (plus one 2-second wake)
  before the installer refuses to continue. Grants change only through
  `database-grants` at a deploy or an upgrade, which stops and restarts
  every installer, so the startup inspection sees every planned change at
  once. A change outside that procedure needs the database operator or a
  superuser, who already holds more authority than the installer would
  gain. PostgreSQL itself enforces every grant and every revocation on each
  statement; the inspection only detects authority beyond the closed list,
  as defence in depth. The 5 minutes is the default chosen on #639.
- **Containing a compromised installer.** The identity check's refusal of
  a disabled login only stops well-behaved code: a compromised process can
  skip it and keep using its session. A revoked grant is enforced by
  PostgreSQL on the next statement, but neither change ends the kept
  session. To cut it off, first disable the login
  (`ALTER ROLE … NOLOGIN`) or revoke the grants, so that the next wake
  cannot reconnect, and then end its backend with `pg_terminate_backend` on
  the installer login's process, found in `pg_stat_activity`; that needs a
  superuser or a role with `pg_signal_backend`. Stopping the installer's
  container also ends it.
- **Timeouts.** These loops stop no work at a time limit and kill nothing.
  The idle gap and the failure backoff only delay the next pass, so they
  write no timeout entry; the provider checks the passes run keep their own
  [timeout entries](#observability-and-health).

### Pre-production development policy

This policy ended for the live deployment when Production went live on
October 3, 2026; the [post-launch schema policy](#post-launch-schema-policy)
now governs schema changes. It stays here as the record of how the
fresh-install baseline was built and of what it never authorized.

Human decision, September 13, 2026: all remaining stewardship implementation is
pre-production until the human explicitly activates production-readiness work.
Maintain a current fresh-install schema baseline. Do not build or test database
or application upgrade/downgrade paths, preserve intermediate development schema
compatibility, or add legacy compatibility code solely for old development
installations. Update the baseline and its model state as functionality evolves,
with fresh-install and current-functionality regression evidence. This standing
policy supersedes upgrade-related acceptance work elsewhere in the plans and
tasks while pre-production continues; do not block phase delivery on it.

Fresh installation, model/schema agreement, current constraints and permissions,
transactions, restart/persistence, failure recovery and current-format backup/
restore tests remain relevant. Business workflows such as campaign transitions,
credential rotation, configuration versioning and cancelling an unapplied setup
are current application behavior, not obsolete software upgrade paths.

This policy never authorizes deleting existing development databases, faking
migration state or claiming compatibility with discarded development schemas.
Keep existing databases/volumes intact and use separately selected empty ones
when required. See the [schema baseline guide](../../../guides/stewardship-schema.md).

The [v1 launch scope](../../../plans/stewardship/v1-launch.md#production-readiness-activation-and-schema-freeze)
records when this policy ends for the live deployment and the schema freeze
that precedes the first live campaign.

Application containers do not race to run migrations. Current startup refuses
an unsupported schema or missing credential file and reports a sanitized,
actionable error. These fresh-install and restart protections remain required
throughout pre-production.

### Post-launch schema policy

Production went live on October 3, 2026. From then on every schema change
reaches the live database through a forward Django migration, while CI, the
local environment and a restore-drill host install the current tree from
scratch. A fresh install runs the baseline and then every forward migration,
so the baseline plus all migrations *is* the current schema, and both paths
must end in the same catalog. The rules:

- **Applied migrations are never edited.** A migration a release has shipped,
  and the SQL it installs, is immutable; a correction is a new numbered
  migration. Never `--fake` a migration or edit `django_migrations`.
  One exception: a migration that cannot run at all, so that no later one can
  mend it, may be mended in place, with its pinned digest, if no site has
  applied it because its release was never published
  ([#3339](https://github.com/epiphany40223/parishkit/issues/3339)). Make
  sure of that first, for every release tag that holds the file
  (`git tag --contains COMMIT`, with the commit that added it):
  `gh release view TAG --json isDraft` must say `true`, and the Administrator
  must confirm that no site was given that version's image by hand. If either
  is in doubt, do not edit it.
- **Each forward migration installs one frozen SQL file**, under
  `src/parishkit/stewardship/schema/migrations/`, that the migration reads
  whole through `Path(__file__)` and never parses; inline SQL is not used. A
  forward migration (any migration after the baseline) must not read the
  `schema/*.sql` baseline files, whose later edits would change what it
  installs. The file starts with a `--` header comment, then
  `SET LOCAL check_function_bodies = false;` (so a body naming an object a
  later migration owns cannot break it) and `SET LOCAL search_path = public;`,
  and ends with a `DO` block that raises unless everything the file installs
  is present, so a partial install fails the migration instead of surfacing
  later. `tests/stewardship/test_schema_migration_files.py` pins each frozen
  file's digest. `campaigns/migrations/0002_family_engagement.py` and its
  `0002_family_engagement.sql` are the model.
- **File names form one repository-wide sequence.** Django numbers migrations
  per app, so two apps can both have a `0002`; the frozen files must not. Name
  each file `NNNN_topic.sql` with the next unused four-digit prefix across the
  directory, whatever the Django migration's own number, so the files sort in
  apply order; make the new Django migration depend on the migration that
  installed the previous frozen file so the database applies them in that
  order too. `0002_family_engagement.sql` (campaigns' `0002`) is already
  applied and keeps its name; the next file, for example
  `stewardship_source.0002_refresh_tick_times`, is `0003_refresh_tick_times.sql`.
- **The coordinator assigns each new number.** Parallel pull requests that
  took the same next number collided in CI, so numbers are reserved in
  [`docs/plans/stewardship/migration-numbers.toml`](../../../plans/stewardship/migration-numbers.toml)
  (number, issue, branch, status), which only the coordinator edits
  ([#2791](https://github.com/epiphany40223/parishkit/issues/2791)). A
  reservation counts once it is on `main`. Since the sequence has no gaps,
  a reserved number also fixes merge order, and an abandoned one is
  reassigned rather than dropped. Before
  pushing a branch with a new frozen file, run
  `tools/stewardship-migration-numbers.py`: it fails when the number is
  already on `origin/main`, reserved for another branch, or used by another
  open pull request (through `gh`; `--offline` skips that), and names the
  next free number, which `--next` prints alone. It warns when numbers
  below the branch's are not on `main` yet. A branch stacked on another
  pull request passes that branch as `--base`.
- **New objects live only in their migration's frozen file.** A table, index,
  constraint, trigger or function that a migration creates is not added to the
  `schema/*.sql` baseline files (`stewardship_family_engagement` is not in
  `tables.sql`): a fresh install creates it by running the migration. A new
  function uses plain `CREATE FUNCTION`.
- **Objects a migration alters get their final definition in the baseline.**
  When a migration changes a function, view, constraint or column the baseline
  installs, the `schema/*.sql` file is edited to the final definition and the
  migration re-creates the object idempotently (`CREATE OR REPLACE FUNCTION`,
  drop-and-add constraint), copied verbatim. For functions, the generic test in
  `test_schema_migration_files.py` checks that the latest frozen file's
  `CREATE OR REPLACE FUNCTION` copy equals the baseline's definition, and that
  a replaced function exists in the baseline or was created by an earlier
  frozen file (a migration-owned function is replaced freely, as every path
  runs its migrations). It checks a replaced view's latest text against the
  baseline the same way (see the next rule); constraints have no such text
  check, and only the upgrade-parity test catches their drift.
- **A view that comes to name a migration's object keeps its baseline
  body.** The baseline creates views with their bodies checked, before any
  migration runs, so a view whose new body names a table or function only a
  frozen file creates cannot take that body in `schema/*.sql`. It keeps the
  last body the baseline can install, and the frozen file's
  `CREATE OR REPLACE VIEW` is its final definition on every install path
  (fresh installs run the migrations too).
  `test_schema_migration_files.py` lists each such view by file
  (`MIGRATION_FINAL_VIEWS`, first used by report emails,
  [#1786](https://github.com/epiphany40223/parishkit/issues/1786)) and
  checks every other replaced view's latest text against the baseline.
- **A replaced function keeps the baseline's attributes.** `CREATE OR
  REPLACE FUNCTION` keeps the owner and grants but resets every attribute
  the command does not name. When the baseline sets one with a separate
  `ALTER FUNCTION` (such as `SECURITY DEFINER` in
  `schedule_reconciliation.sql`), the frozen file repeats that statement
  after the replacement and its `DO` block checks it;
  `test_schema_migration_files.py` enforces this for `SECURITY DEFINER`.
  The upgrade-parity test cannot catch the omission, because a fresh install
  runs the same migration.
- **New SQL names `pg_catalog`'s jsonb and containment operators.** An
  unqualified operator is resolved through `search_path`, and PostgreSQL
  chooses the closest argument-type match among every schema on the path, so
  `pg_catalog` first in a function's fixed path does not by itself keep a
  look-alike in `public` from winning. Every frozen file after 0178 therefore
  writes `?`, `?|`, `?&`, `@>` and `<@` as `OPERATOR(pg_catalog.?)` and so on
  (a replaced baseline function's copy equals its latest frozen copy, so the
  baseline follows), for example
  `settings OPERATOR(pg_catalog.?) 'organization_id'`;
  `test_schema_migration_files.py` refuses a bare one in those frozen files
  (comments and string literals aside), and the files up to 0178 keep theirs,
  since applied files are never edited. Migration 0179
  ([#2166](https://github.com/epiphany40223/parishkit/issues/2166)) did this
  for every `SECURITY DEFINER` function, and a database test refuses a
  definer function that uses one bare. The control that matters is that no
  runtime login can create an operator at all (the upgrade check below);
  qualifying is defense in depth. The rule names these five, the subject of
  #2166; every other unqualified operator (`=`, `||`, `->` and so on) and
  unqualified function name has the same exposure, and so do the invoker
  functions that keep their bare operators until a migration replaces them
  for another reason, which run with the owner's rights when a definer
  function calls them or a definer's write fires them. All of these rest on
  the no-`CREATE` control alone.
- **Upgrade parity is tested.** `tests/stewardship/database/test_upgrade_parity_postgresql.py`
  installs the previous release tag's tree (the nearest
  `stewardship-v*` or older `v*` tag before HEAD of a published release; see
  [Versioning and releases](../../intro/spec.md#versioning-and-releases))
  in a second database, migrates it with the current tree and compares the schema inventory with a fresh install of the current
  tree built in a third database; any difference fails CI, whose database
  shards therefore check out the full history. A dumped and restored install,
  with the real logins and grants, is compared with its source in
  `tests/stewardship/test_database_provisioning_container.py`. The last
  published release's image, upgraded on a server's path to the image built
  from the tree, grants included, is compared with a fresh install in
  `tests/stewardship/test_release_fingerprint_container.py`, and once more
  with the image that a release publishes
  ([HT-R-045](../../host-tooling/spec.md#the-schema-fingerprint)). Downgrade
  remains by database restore only.
- **A login never loses a privilege by accident.** `database-grants` never
  revokes: it refuses a login holding a table or column privilege the new
  release no longer declares, and a service refuses to start while its login
  holds `EXECUTE` on an undeclared definer routine. Both stop an upgrade with
  the site down, and no database test sees it, because CI provisions every
  database fresh
  ([#2573](https://github.com/epiphany40223/parishkit/issues/2573)). So
  `tests/stewardship/fixtures/runtime-grants.txt` records every login's
  declared privileges, and `tests/stewardship/test_grant_snapshot.py` runs the
  admission over it. A new privilege only needs the file regenerated (the
  failure prints the command). An intended narrowing needs a forward migration
  that revokes the privilege from that login by name, or drops its object, which
  the upgrade runs before `database-grants`, and an entry in that test's
  `NARROWINGS` naming the migration. On
  the users upgrade's base that migration is still pending, so a grant a site
  may hold there also needs `runtime_grants.CLOSURE_REVOKES` or
  `CLOSURE_TABLE_REVOKES` (the latter covers only the backup login).

Adding a forward migration, in order:

1. Write the frozen file with the header, `SET LOCAL` lines and closing `DO`
   block described above, named by the sequence rule with the number the
   coordinator reserved; check it with `tools/stewardship-migration-numbers.py`
   before every push.
2. Pin its digest in `tests/stewardship/test_schema_migration_files.py` and
   add its allowlist line to both `.dockerignore` and
   `deploy/stewardship/Dockerfile.dockerignore`.
3. Write the Django migration after `0002_family_engagement.py`: `RunSQL` of
   the file read through `Path(__file__)`, and the model-state operations.
   Its `dependencies` name its own app's latest migration *and* the Django
   migration that installed the previous frozen file, so the files apply in
   prefix order; for example `stewardship_source.0002_refresh_tick_times`
   depends on `("stewardship_source", "0001_initial")` and
   `("stewardship_campaigns", "0002_family_engagement")`. A test in
   `test_schema_migration_files.py` checks that chain.
4. Edit the `schema/*.sql` baseline files only for objects the migration
   alters, as above.
5. Run `python -m django makemigrations --check --dry-run` (as CI does) to
   prove the model state matches the models.
6. Regenerate `tests/stewardship/database/schema-baseline.json`; the
   [schema baseline guide](../../../guides/stewardship-schema.md#equivalence-and-regression-evidence)
   describes that fingerprint. If a login's declared grants changed, also
   regenerate the grant snapshot (above).
7. Announce the change in the release notes, which tells operators to run the
   [scripted upgrade](../../../guides/stewardship-deployment-runbook.md#scripted-upgrade)
   with `STEWARDSHIP_SCHEMA_CHANGE=1`.

### Production upgrades

Production is upgraded by the deployment runbook's
[upgrade](../../../guides/stewardship-deployment-runbook.md#upgrade)
procedure, normally through its
[scripted upgrade](../../../guides/stewardship-deployment-runbook.md#scripted-upgrade),
under the [post-launch schema policy](#post-launch-schema-policy). Only the
broader checks named at the end of this section stay deferred. The
one-command installer and the automatic updater that are to run these
steps unattended
([#3215](https://github.com/epiphany40223/parishkit/issues/3215),
[#3214](https://github.com/epiphany40223/parishkit/issues/3214)) are
specified, with Stewardship's module, in the ParishKit
[host-tooling spec](../../host-tooling/spec.md#stewardship), a draft
under review. Once the updater ships, it is the one upgrade path: the
scripted upgrade retires, and a hand-run upgrade is the updater run by
hand
([HT-R-033](../../host-tooling/spec.md#host-state-and-locks)).

The updater is built but on no server yet; a person puts the first one in
place ([P-12](../../host-tooling/spec.md#re-runs)), and its
[timer](../../host-tooling/spec.md#timer-and-policy) starts it by itself
only once a person has turned that on. It runs the same host half as the
scripted upgrade and the local environment's `deploy`. *Decided (2026-12-19,
on #3216; written in [#3468](https://github.com/epiphany40223/parishkit/issues/3468)):*
it sets a run ID, and only then the host half differs, as
[HT-R-047](../../host-tooling/spec.md#the-host-half-under-the-updater) says.
Everything below describes the run without it. On a server that has the
updater's state, which none has before the updater is in use, the scripted
upgrade refuses, and the scripted rollback and `pk-restore` first take the
updater's locks
([HT-R-033](../../host-tooling/spec.md#host-state-and-locks)). After an
updater run that failed or was cut short, the updater's `--resume` goes on
with the change, and its `--record-running` records the release that runs
once one of those tools has gone back
([HT-R-046](../../host-tooling/spec.md#host-state-and-locks); the runbook's
[On a server with the updater](../../../guides/stewardship-deployment-runbook.md#on-a-server-with-the-updater)).
Before it installs a newer release, the updater installs that release's own
updater and hands the run over to it; when that fails, nothing is stopped,
and a person who must can install the new updater by hand with its
`--install-self`, run from a copy taken out of the verified image
([HT-R-048 to HT-R-052](../../host-tooling/spec.md#updating-itself-first);
the same runbook section).

A production upgrade pulls the pinned image while the site is up, then
stops the background services, including one that keeps restarting
([#4091](https://github.com/epiphany40223/parishkit/issues/4091)), and takes
a backup, abandoning the upgrade
if that backup has no recorded off-host copy (in Production only the
[copy to Google Drive](../../../guides/stewardship-backup-runbook.md#off-site-copies-to-google-drive)
counts, never the operator's own copy job; two exceptions are below); only
then does it stop web,
retarget the image, run migrations and grants when the upgrade check says
they are needed, and restart services. It refuses before the retarget when
Docker does not answer what runs, and before it stops anything when a
`mail-dispatch`, `worker` or `scheduler` container, running or stopped, has
a runtime mail fallback that the upgrade would undo
([#3492](https://github.com/epiphany40223/parishkit/issues/3492)).

*A site that is down while the internet is bad*
([#4023](https://github.com/epiphany40223/parishkit/issues/4023)). The copy
is required so that a change never begins with the only backup on the disk
it may damage; a site that is up loses nothing by waiting for it. One that
an earlier run left down does, so there, and only there, a person may set
`STEWARDSHIP_WITHOUT_INTERNET=1` for a scripted upgrade or rollback. That run:

- refuses, before it stops anything, while web runs, in the local
  environment and under the updater;
- fetches nothing, and refuses an image that is not on the host by its digest;
- still makes its own backup, and goes on only once the set on the server is
  proved whole: its manifest has the digest the backup recorded, and both
  sealed files are as that manifest says (one minute to find it and 30 to
  read it, each logged);
- holds the off-site copy lock from the start, before its backup, so that no
  uploader cron starts can keep the site down. It waits two minutes for one
  that runs, logged, then refuses and says how to stop it;
- does not try the off-site copy, and says so there and in its last lines.
  The uploader's next pass that reaches Drive copies the set, as after any
  outage, and the off-site alarm is unchanged;
- keeps the route-out checks. The egress probe gets a fixed public address,
  and its result says that it ran without the internet; with the internet away its public targets
  prove little, but the network's own settings, the host's ports and the
  `INPUT` drop are checked as always;
- asks for the sign-in page at the local proxy, as under the updater.

A run without the variable that finds web down, and fails at the pull, at
that name or at the copy, names the variable at its end. *Rejected:* going on
without being told, since a person should know that the only backup is on the
server; and trying the copy first, which on a slow link can take four hours
with the site down.

The second exception is the updater's: when it goes back by itself, it tries the
copy for ten minutes and then goes on without it
([#4116](https://github.com/epiphany40223/parishkit/issues/4116);
[its rules](../../host-tooling/spec.md#stewardship)). A rollback by hand
still needs its copy, unless a person sets the variable.

*A connection that breaks*
([#4086](https://github.com/epiphany40223/parishkit/issues/4086)). A run by
hand whose output nobody sees any more goes on to its end from the retarget
on, or when web was down as it began: ending would leave the maintenance page
up until somebody comes back. Before that it ends at its next step, and its
clean-up leaves the site as it was, because Ctrl-C at the computer it was
started from looks the same on the server, and a run nobody watches must not
take the site down. A signal ends it in every phase. A run by hand refuses,
before it touches any service, beside another that holds the upgrade lock,
since that one may go on unseen. None of this holds for the updater's runs
([HT-R-047](../../host-tooling/spec.md#the-host-half-under-the-updater)).

After the services have started, no check passes without an answer
([#3494](https://github.com/epiphany40223/parishkit/issues/3494)). Four
questions are asked once more, under the same limit
([PS-R-012](../../process-safety/spec.md#limits-stopping-and-reaping)): the
online services, their states, the project's containers with their settings,
and the running services. The images and each source check are asked once, the
public origin's sign-in page up to six times. With no answer the run fails
with the site left up, and names what was not checked. An online service
that Docker does not list as running
counts as not checked for its database sources. So does every service left
once that list has no answer or two source checks in a row reach their limit,
so that a Docker that hangs does not hold the run for an hour. A one-off
container never counts as its service in the states.
The image of a provisioned deployment
changes only through the image-retargeting command, which rewrites the rendered
topologies and the provisioning record under the offline startup exclusion and
refuses any other change of the inputs that record keeps, except the
`admin_starts` limit ([#4011](https://github.com/epiphany40223/parishkit/issues/4011)).
The `upgrade-check` command, which renders the upgrade check while the site
is up, first compares the deployment YAML with the record by the same rule
([#4181](https://github.com/epiphany40223/parishkit/issues/4181)), and
refuses with "ERROR: deployment YAML changed: FIELDS. …": the names of the
fields, never a value, and how to go on. So neither the scripted upgrade nor
the updater stops web for a YAML that the retarget would refuse, unless it is
edited while they run; `tools/stewardship-dev-deploy.sh` ends there too. A
scripted rollback asks the older image, so one to a release from before this
check still meets the refusal with web down. A record that
is missing or cannot be compared refuses nothing there: the command goes on
and leaves it to the retarget, and says so last, after any other refusal
("NOTE: the deployment YAML could not be compared …"). Each release judges by
its own rule, and the updater asks the running release first, so a release that lets one more field change says to
change it after the update. The operator then runs the migration profile and the
grants command, or skips both when the new image's upgrade check proves from
the live database that neither would change anything, and starts the
services, as the
[release image guide](../../../guides/stewardship-release-image.md) and the
runtime guide describe. The upgrade check also refuses the identity drift
that every runtime login's admission refuses (see **Grant admission**
above), and the backup login's definer, sequence and `CREATE` authority
that its backup admission refuses, so an upgrade onto a drifted catalog
stops before its services would all refuse to start or its next backup
would fail. For every other runtime login it compares the right to run
definer functions, in both directions, and refuses a sequence privilege and
`CREATE`, with the SQL of that login's own admission. Only a missing function
of an offline login is judged differently: its admission tolerates one, the
check does not. Functions that run with the caller's rights add nothing and
are not compared. `TEMP` on the database is refused for every runtime login,
the backup login too. So a rollback to a release that would refuse to start
over such a right is refused before anything stops
([#4345](https://github.com/epiphany40223/parishkit/issues/4345)). The release
that is asked judges by its own check, so this does not help a rollback to a
release from before it. The check also answers false on any operator outside `pg_catalog`
other than the `pg_trgm` extension's own (#2166), so a release with no
schema change stops on any of these; a schema-change upgrade runs the commands
anyway, and then only each runtime login's admission (which refuses
those rights, not operators) stands guard. The migration login has no runtime admission, so the
`database-roles` and `database-grants` commands' role check and the
migration profile's own identity check refuse the same drift for it (#389).
In those checks and in the upgrade check, the migration login owns the
schema and is exempt from the ownership check, and only from that one.
The commands' role check refuses the same drift for every other login too.
That upgrade check and the upgrade-parity test are the
automated upgrade checks in v1; broader migration checks and upgrade readiness
checks remain deferred. Migrations must be forward-safe for the
declared rollout; destructive column removal follows expand/migrate/contract
across releases.

Rollback instructions distinguish application rollback (only when schema is
compatible) from database restore.

**Services a release no longer starts**
([#3901](https://github.com/epiphany40223/parishkit/issues/3901)). The host
half stops what the old Compose file starts, and starts and checks what the
new one does. A service that moved under a profile in between is therefore
stopped and never started again. After the other online services have started,
the run removes the stopped containers of the services with a profile, by
name, because they would keep the old image on the host. It never removes a
running container, a one-off or a volume; when the removal fails, the run says
so and goes on, and the next upgrade tries again. A rollback to a release that
starts such a service creates and starts it again.

**Service images** (#3126). A release pins the images of PostgreSQL, Valkey
and Caddy by digest, and a scripted upgrade or rollback ends with each of
them running the pinned one. The rendered Compose file alone proves nothing:
it names the new image whether or not a container runs it, and the online
services' start recreates only Caddy. So the host half compares, for each of
the three, the digest in the image reference Docker says the running
container was created from with the target release's. A digest that cannot be
read, on either side, is a refusal and never "no difference"; a container
that is missing, stopped, restarting, doubled or not healthy counts as a
difference. (Docker calls a container that keeps crashing running.)

- *Before anything stops* it asks the target image which three images it
  pins (a rollback asks the previous release), compares them with what runs,
  and fetches each image that moves and is not on the host yet, under the
  release pull's time limit. A failed or expired fetch leaves the site
  running untouched.
- *Refused, also before anything stops:* another PostgreSQL major version,
  in either direction. The major version is the `PG_MAJOR` the official image
  sets, read from the running container and from the new image. Each version's
  image keeps its data in a directory named after it, so the wrong one would
  not fail but start on another, usually empty, database; a major version
  needs a data upgrade of its own. An image of the same major version built on
  another Debian release (the `pgdgNN` in `PG_VERSION`) is refused too: its C
  library may sort text differently, and text indexes would then give wrong
  answers without an error until they are rebuilt. So is a Valkey older than
  the running one's line (`VALKEY_VERSION`, 9.2 to 9.1), because it may not
  read the newer line's data files. A version that cannot be told on either
  side is refused too. Only a service with no container left is not compared:
  for PostgreSQL that is a full stop that stopped partway, whose run had
  passed this check.
- *After the retarget*, with every online service stopped and the pre-upgrade
  backup taken, a moved PostgreSQL takes the
  [full stop](#checks-rollout-and-rollback) a layout change takes (once, when
  both apply, and after the same wait for one-off containers), which recreates
  Valkey with it. A moved Valkey alone is
  recreated alone while PostgreSQL keeps running, which takes about ten
  seconds: nothing that signs in to it runs, no one-off has a route to it,
  and its data is a bind mount. What runs is then compared again, and a
  difference stops the run with the maintenance page up. Caddy is recreated
  when the online services start, as before.
- *The final check* prints one line naming the version and digest each of the
  three really runs, and a difference from the rendered file fails the run.

When nothing moves, nothing more is pulled, stopped or printed than that line.
A run that stops partway is safe to repeat: the repeat compares what runs, not
what the file says, and the images are already on the host. When it finds web
down and PostgreSQL not running healthy, it finishes the full stop before
anything needs the database.

A rollback moves each service to the image the previous release pins, by the
same steps and with the same refusals. When a new PostgreSQL image does not
start, the scripted rollback cannot begin, since its check and its backup need
the database. It then says so and never points to a database restore; the
runbook's
[service images](../../../guides/stewardship-deployment-runbook.md#service-images-3126)
section gives the commands that put the previous images back first.
Recreating Valkey opens the `limiter_state_lost` alert ("Sign-in rate limiter
state was lost"), which clears by itself after five healthy minutes; the run
says so.

`pk-restore` does not compare images. Its step 8 always recreates Valkey on
the rendered image, and it leaves PostgreSQL on the image it runs, which the
next scripted upgrade moves. Only when the database layout changes does its
full stop start both on the rendered images, without these version checks. The
local environment's `deploy` runs this host half, so it has all of the above.

Every upgrade pulls a new release image and none is ever removed by Docker
itself, so after a successful scripted upgrade or rollback the host prunes
old release images (#1661). It removes only images of the stewardship
release repository, one at a time by image ID and without force, so Docker
also refuses an image a container uses or another repository shares. It
keeps every image a container on the host uses, running or stopped, the
release just started, the replaced release (the image an application-only
[rollback](../../../guides/stewardship-deployment-runbook.md#rollback) moves
back to), and the newest few other release images (four by default,
configurable), so a catastrophic rollback under the fail-forward policy
finds the previous release on the host without a registry pull. It
then clears Docker's build cache, which holds no images or volumes and which
a host that only pulls never needs. It never removes a volume, never
removes an image of another repository and never uses Docker's blanket
prune commands for images, containers or volumes. It logs each image it
removes or keeps and the disk space freed, offers a dry run that removes
nothing, and a pruning failure is a warning that never fails the upgrade.
It prunes only when the upgrade knows the replaced release as a release
digest different from the one just started; otherwise (an unreported
replaced release, or a re-run of the same digest) it skips pruning and
says so. Any failure while finding what to keep, other than a protected
image that is not on the host, stops it before anything is removed. On a
server that has the updater's state it first takes the updater's locks, or
refuses, but for the updater's own run of it, which holds them
([HT-R-033](../../host-tooling/spec.md#host-state-and-locks)). Real
removal is the default; the dry run and skipping the pruning are opt-in.
The Administrator approved that default (#1671) after reviewing a
Production dry-run log.
The local laptop environment's deploy does not prune: its images are built
in its VM and its build cache speeds the next build.

### Operator ssh key exchange

Every ssh connection the Stewardship operator tools open (the scripted
upgrade and rollback, the development deploy, the local environment's
laptop half, and the
[operator scripts](../../../guides/stewardship-operator-scripts.md)) offers
only hybrid post-quantum key exchanges (#2594): `mlkem768x25519-sha256`,
then `sntrup761x25519-sha512` under its OpenSSH 9.9 name and its older
`sntrup761x25519-sha512@openssh.com` name. A connection whose two ends share
none of them fails; it never falls back to a classical key exchange, whose
recorded traffic a future quantum computer could decrypt. Both ends need
OpenSSH 8.9 or newer, the first release that offers
`sntrup761x25519-sha512@openssh.com` by default (9.0 prefers it).

ssh refuses a whole list over one name it does not know, so each tool first
asks the operator's ssh which key exchanges it knows (`ssh -Q kex`, which
connects nowhere) and offers only those of the list. When it knows none, or
the question fails, the tool says so and stops before any connection. Every
call also sets `ControlPath=none`, so it never reuses a shared connection
(`ControlMaster`) that the operator's own ssh configuration opened, whose key
exchange was settled without the list; an operator who signs in with a
password is therefore asked at each call.

The list is defined once, in `tools/stewardship-ops/ssh-kex.sh`, and every
call passes it; a unit test fails on any line of those tools that names a
program, variable or option of the ssh family and is neither such a call nor
on its list of known mentions. When ssh fails with its own status 255, the
tool also prints what the key exchange error means; the deployment runbook's
[Before you start](../../../guides/stewardship-deployment-runbook.md#before-you-start)
gives the errors and the fixes. Host and user keys stay classical, because
OpenSSH has no post-quantum signature keys yet. Three connections are not the
operator tools' own and are not covered: git's to GitHub, Lima's own
(`limactl`) to the local environment's VM, and the connection to a jump host
(`ProxyJump`) in an operator's ssh configuration.

### Users upgrade from sign-in rules

The [Users revamp](../admin-portal/spec.md#portal-user-management)
([#952](https://github.com/epiphany40223/parishkit/issues/952)) replaces
hosted-domain and exact-address sign-in rules with one list of users, each
with one role. Production converts its rules once, in two releases, under the
[post-launch schema policy](#post-launch-schema-policy); each deploy needs the
Administrator's approval as usual. These are default decisions, which the
Administrator may override.

1. **Read-only preview first.** An earlier release adds
   `pk-admin users preview-upgrade` and an **Upgrade preview** panel on the
   Portal users page (both since retired: the panel with the users release,
   the command with
   [#2780](https://github.com/epiphany40223/parishkit/issues/2780)). Both
   ran one read-only function, the same one
   `upgrade-users --preview` prints, and listed exactly what the conversion
   would do. For it, `database-grants` also lets the web login execute the two
   narrow read functions of step 3 (#952 slice 2):
   - first, every address that holds Administrator today, each kept as an
     Administrator user (the list the operator confirms in step 3);
   - each domain rule, and every recorded Google identity it admits today
     that has signed in before (enabled, its email suffix and recorded
     hosted-domain claim matching the rule, and no address rule for its
     address), with the user each becomes;
   - each address rule's roles and the role it will keep;
   - each empty-role (deny) rule, which will be dropped, and by address and
     Name each recorded domain identity it overrides today; with no user, that
     address stays denied after the upgrade; and
   - what will not carry over: each domain rule's people who have never
     signed in, and disabled identities, which are not converted.

   The Administrator can add any missing address as an ordinary user (an
   address rule) before the upgrade, so nobody they expect is locked out.
   Losing any other user is acceptable: in Production only the parish's
   existing Administrator access must survive, and anyone else can be
   re-created as a user afterwards. So the conversion carries over what the
   preview shows and needs no special handling for any other case.
2. **Conversion as one configuration change.** The conversion follows the
   preview's rules exactly:
   - every Google identity that a domain rule admits today and that has signed
     in before becomes a user with that domain rule's highest role (Staff or
     Ministry leader); its Name is the
     [default from ParishSoft](../admin-portal/spec.md#name-from-parishsoft),
     or the email's local part when no Member lists the address;
   - every address rule becomes a user with its highest role, and keeps its
     address; its Name is chosen the same way;
   - deny rules are dropped: with domain rules gone, an address with no user
     is already denied.

   It writes one new configuration version through the configuration
   installer's normal base-digest, schema-validation, prepare/manifest and
   activation protocol, with audit; stored versions are never edited. It runs
   on the installer implementation, not as a second YAML writer. Domain rules could never hold Administrator, so
   every Administrator is already an address rule and keeps that role, and
   converted identities get at most Staff, so no Administrator alert fires.
   The last-Administrator guard always holds: activation is rechecked, and the
   conversion refuses to activate, failing closed with the preview's
   explanation, rather than leave no Administrator. One audit event records
   the conversion's counts. A configuration already in the users form is left
   unchanged, so a repeat or resumed run is a no-op.
3. **Who runs it, and when.** The conversion is part of the deploy of the
   release that brings users, in the same offline step as its migrations,
   while web, workers, scheduler, online installers and proxy are stopped
   (the [production upgrade](#production-upgrades) already stops them). It
   runs as `pk-stewardship upgrade-users` in the `admin-recovery` one-shot
   profile, under the same offline interlock, installer service identity and
   narrow authority-directory mount as
   [offline Admin-access recovery](#offline-admin-access-recovery). It
   requires a named operator and reason, and its tagged operator-upgrade
   ConfigurationChangeRequest records that operator as its actor, not a
   fabricated PortalUser. The order is fixed:
   1. **Preview:** `upgrade-users --preview` prints the same preview as step
      1 and changes nothing. The operator must confirm the list of
      Administrators to be kept, not just the run: the conversion takes it
      as `--confirm-administrators` (comma-separated) and is refused if it
      differs, never confirmed by default.
   2. **Convert:** the first migration of the release has already added the
      new columns while every SQL function still joins
      `stewardship_domain_rule`, and `database-grants` has given the
      `admin-recovery` login the two narrow read functions the conversion
      uses (recorded identities, and the ParishSoft Member names of only the
      active rules' and recorded identities' addresses, with no address
      argument, so it is no lookup for any other address); the command
      then activates the converted configuration. A compromised web
      database login can still insert a portal user (a recorded Google
      identity) for any address and then read that address's names. That is
      weaker than its existing ability to match an Admin rule, and each guess
      is recorded. New user's
      [Name from ParishSoft](../admin-portal/spec.md#name-from-parishsoft)
      lookup (migration 0053) answers any typed address. Its definer answers
      only for an Admin session key that names a live session (begun after
      the latest Admin-access recovery) whose user is an Administrator at
      that moment, records its own audit event for each lookup (that
      Administrator and the number of names returned, never the address)
      and refuses a 61st lookup by one Administrator within an hour, counted
      from those events. Since migration 0057
      ([#995](https://github.com/epiphany40223/parishkit/issues/995)) the
      database holds only a digest of each Admin session key and the
      definer compares the digest of the key it is handed, so a compromised
      web database login cannot replay a session value it reads from
      `stewardship_portal_session` or `django_session`; it would need a key
      from a live browser cookie. Against a login that holds such a key,
      the per-Administrator cap and the audit still hold: at most 60
      addresses' names an hour for each Administrator with a live session,
      each lookup traced to that Administrator. The Users page's ParishSoft
      Ministry leaders table (migration 0054, replaced by 0057 the same
      way) has the same session check and audit but takes no address: with
      a live Administrator's session key, it shows the leaders without a
      user (names, Member DUIDs, addresses and Ministries), exactly what the
      page shows that Administrator. The page
      also limits
      each Administrator's lookups per minute and refuses them while the
      limiter is unavailable. SQL's activation guard
      refuses it, and any other activation into the users form, unless every
      address that held Administrator keeps an Administrator user.
   3. **Swap functions:** the second migration replaces the SQL functions.
      Its self-verifying `DO` block raises, so the migration fails, unless the
      active configuration is in the users form.
   4. **Start:** only then are the grants applied and the services started.
      The release's startup validation also refuses to start web, workers or
      scheduler on an unconverted configuration.

   If the conversion fails or is refused (an unresolved installation or a
   YAML/database mismatch, which the existing installer protocol must recover
   first, or the last-Administrator guard), the services stay down: the
   deployment fails closed and never runs the new SQL functions on an
   unconverted configuration. An interrupted run resumes by operation ID.
   When SQL's activation guard refuses the conversion after the YAML manifest
   already names it, the refusal is recorded as the request's failure in the
   activation transaction and the installer selects the base manifest again,
   as for any other refused activation (#952 slice 3). The configuration
   stays coherent on its sign-in rules, so
   [offline Admin-access recovery](#offline-admin-access-recovery) still
   runs; a failed receipt is terminal, so a new attempt needs a new
   operation ID. Any other abort of that activation transaction (a
   deadlock, a statement timeout, any error other than SQL's refusal) is
   recorded and restored the same way: the upgrade runs offline, so a retry
   would only fail again. A crash or lost connection between the YAML switch
   and the activation records nothing; `upgrade-users` then refuses a new
   operation with an instruction to resume the interrupted one by its
   operation ID or to run `recover-admin`, which records that upgrade failed
   and selects its base again before it begins.

   The order runs as one offline step of the deploy (#952 slice 4).
   `pk-stewardship migrate --users-upgrade-base` applies every pending
   migration except the swap and any migration that depends on it, and
   never unapplies one: once the swap is applied, it is the full migration.
   `database-grants` then gives the conversion its read functions,
   `upgrade-users` previews and converts, and the full `migrate` and
   `database-grants` follow. A function or table that a migration depending
   on the swap creates is granted only once that migration is applied, as the
   applied migrations record it, so the grants on the base skip it and the
   final grants add it. Likewise, a column grant that such a migration
   revokes (mail dispatch's token ciphertext reads, #389) is still held on
   the base, so the grants there admit it without granting it until that
   migration is applied. The scripted upgrade
   (`tools/stewardship-upgrade-host.sh`) runs exactly this in its step 4
   when the operator supplies the conversion's inputs (operation ID,
   operator, reason and the confirmed Administrators, all four or none, never
   for a rollback); without them, a release whose swap refuses the
   unconverted configuration stops at its migration with the maintenance
   page up, nothing of the swap committed, and the run is repeated with
   them. A repeat after a base migration that stopped partway, which leaves
   migrations outside the swap pending, reuses the first run's step-1
   backup as its restore point (`backup --users-upgrade-resume`, within the
   24 hours `migrate` requires) and logs that it did; each step-4 command
   runs in a named one-off container that a time limit or a signal kills
   and removes by name. The
   [deployment runbook](../../../guides/stewardship-deployment-runbook.md#users-upgrade-952)
   gives the commands.

   **Recovery in every state.** `upgrade-users`, `recover-admin` and
   `preview-admin-recovery` admit a database whose only pending migrations
   are the swap and its dependents, as well as a current one, so
   [offline Admin-access recovery](#offline-admin-access-recovery) works
   before the conversion, after a refused or interrupted one (above), after
   it with the swap still pending, and after the swap. The `backup` command
   admits that state too, so a repeated deploy's step-1 backup runs
   and its set restores exactly that state (`restore-check` reports such a
   set as `swap_pending`, below). The scripted upgrade's step-1 off-site
   copy (`upload --require-digest`) admits exactly what a fresh step-1
   backup admits, through the same rule
   ([#3191](https://github.com/epiphany40223/parishkit/issues/3191)), so the
   repeat can copy the set it just made. It does not admit the database
   behind `backup --users-upgrade-resume` (above), whose pending
   migrations lie outside that rule: the uploader still answers `schema`
   there and that resume abandons at its off-site copy, which only the
   users swap's own release can reach. Once the swap is applied, its
   dependents are every later migration that depends on it, so the same
   rule lets a repeated deploy finish a release whose migrations stopped
   partway; anything pending outside them is refused by both, and the
   repeat abandons with the maintenance page up. The uploader's scheduled
   and `--wait-lock` passes, request-mode backups and every other command
   and service still require the current schema. Offline Admin-access
   recovery never depends on the conversion's grants: only `upgrade-users`
   requires them, and it refuses with an instruction to run
   `database-grants` when they are missing.

   Considered and rejected: shipping the new SQL functions with a domain-join
   fallback until an Administrator converts online after startup. The
   application would then carry both authorization models in Python and SQL,
   and the Users page would run on an unconverted configuration for an
   unbounded window, so lockout and privilege bugs could hide in the mixed
   state. The read-only preview in an earlier release already gives the
   Administrator time to review and fix the outcome, so the offline step only
   applies what was previewed.
4. **Schema migrations** (two consecutive free numbers, assigned centrally):
   - the first adds `name` and `role` to `stewardship_address_rule`, with a
     check constraint that ties `roles` to the cumulative set of `role`
     ([data model](../data/spec.md#administration-user-and-policy)); both are
     empty only on the immutable rows of configurations activated before the
     upgrade;
   - the second replaces the SQL functions that decide access by joining
     `stewardship_domain_rule` (session admission, export authorization,
     Ministry scope, the role-derived leader scope and policy activation's
     security alerts and denial-namespace reset) so they read only the users
     projection. Each replacement starts from its latest prior definition with
     only that change, keeps its attributes (the leader scope stays SECURITY
     DEFINER), and the file ends with the self-verifying `DO` block, which
     also refuses unless the active configuration is in the users form. A
     database with no active configuration (a fresh install) and a deployment
     still in initial setup, judged as startup judges it, have nothing to
     convert and pass. The policy projection and completeness triggers stay
     as they are: they validate rows and grant nothing, and initial setup
     still wrote an exact-address rule until the setup wizard wrote users
     (migration 0055, #993, below);
   - the Ministry leaders function of migration 0042 (PR #939) needs no
     migration to become callable by the web login: EXECUTE is a
     `database-grants` entry, added with the leaders import if it needs it;
   - nothing writes `stewardship_domain_rule` or `stewardship_address_grant`
     any more.

   No migration has dropped those tables or the retired Ministry assignment
   tables yet; one may once nothing reads them. Their history stays in the audit
   log and the immutable configuration versions.

Acceptance criteria for the upgrade (Administrator decision, #952):

- every address that holds Administrator before the upgrade can still sign
  in as Administrator after it;
- the conversion refuses, and the deployment stays down, rather than drop the
  last Administrator or any Administrator on the confirmed list; and
- if anything still goes wrong, the documented
  [offline Admin-access recovery](#offline-admin-access-recovery) is the
  fallback, and it works on a converted configuration.

Once the conversion has activated, an application rollback to the previous
release is not compatible: its code and SQL functions expect the sign-in
rules. Under the fail-forward policy, a problem is fixed in a new release; only
a catastrophic failure restores the pre-upgrade backup, the database and the
YAML configuration manifest together, plus the previous release.

Once the configuration holds users,
[offline Admin-access recovery](#offline-admin-access-recovery) writes and
previews Administrator users in the same form; the Name is optional
(`--name`) and defaults to the email's local part. A users configuration
has its own request formats (`users-patch-v10` for Admin edits,
`integration-credential-users-v10` for a credential update and
`operator-recovery-users-v10` for recovery; #952 slice 3), each keeping every
rule of its `source-cadence-v8` counterpart with the users list in place of
the sign-in rules. The same three formats build a configuration with
[remembered reminder series](../data/spec.md#schedule-revisions-and-fulfillment)
(`campaign-series-v11`, migration 0075,
[#469](https://github.com/epiphany40223/parishkit/issues/469)). Its candidate
uses that schema when the base, or an Admin edit's patch, has the series
section; the base and patch alone decide, so a retry rebuilds the same
candidate. Recovery and credential updates keep the series unchanged, and the
`upgrade-users` command treats such a configuration as already converted.

Bootstrap (`bootstrap --admin-email`) writes a users bootstrap
(`bootstrap-users-v10`, [#993](https://github.com/epiphany40223/parishkit/issues/993)):
its only record is the initial Administrator user, Named by the email's local
part. The setup wizard's request over it (`initial-setup-users-v10`) activates
a `users-v10` configuration, so a fresh install starts its services after setup
with no `upgrade-users` step. Offline recovery during setup uses
`operator-recovery-users-v10`, adds an Administrator user and keeps the users
bootstrap, so setup can still finish. Migration 0055 admits both names and
teaches each bootstrap and setup guard both forms, binding each setup format
to its own bootstrap form. A deployment bootstrapped before #993 keeps its
exact-address bootstrap and the `initial-setup-patch-v7` format: the users
release's startup refusal of sign-in rules still exempts it while it is in
initial setup, and it runs `upgrade-users` once setup finishes. Running
`upgrade-users` automatically at setup completion was rejected: it is an
offline, operator-confirmed conversion with its own audit trail.

Such a deployment may be part-way through setup with an Administrative access
step that the earlier release saved. The migration leaves that saved step as
it was. If the step granted a Staff or Ministry-leader hosted domain, Review
and Finish refuse the draft. The refusal says that domains no longer grant
access and links to the access step. The Administrator lists each person's
address and saves the step again. A domain is never silently dropped, because
that would quietly remove people's access. A step saved with empty domain
lists is still read as it is.

### Report email conversion

Report emails replace the Daily and Weekly Admin digests in one release
([#1786](https://github.com/epiphany40223/parishkit/issues/1786); the
[report-emails spec](../report-emails/spec.md#migration-of-the-daily-and-weekly-digests)
says what converts). The release's frozen migration rewrites the shared
guards and functions; the rows are converted afterwards, offline, by
`pk-stewardship upgrade-reports` in the `admin-recovery` one-shot profile,
because the configuration document is in the YAML authority store too. Its
operator upgrade request (operator `system`, reason "#1786 conversion",
request schema `operator-upgrade-reports-v12`) installs the converted
configuration through the installer's journaled path, and its activation
retypes each digest definition in place. It needs no inputs and does
nothing once nothing is left to convert, so the scripted upgrade runs it in
step 4 after the migrations and the grants on every upgrade. Web, workers,
scheduler and mail dispatch refuse to start while the applied
configuration still holds a digest.

- **Precheck, before the window.** Schedule the window away from the
  digests' send times, and run, read-only with the operator login, the
  migration's three counts: digest occurrences `pending`, `running` or
  `delivery_unknown`; digest messages not `delivered`,
  `permanent_failure` or `cancelled`; and digest tasks `queued`,
  `running`, `retry_wait` or `abandoned`. Resolve any old stuck one
  (Sent mail, Background work) before the window: any count above zero
  makes the migration refuse. Also list the digest occurrences that
  failed without a fulfillment: each digest with one gets one coalesced
  catch-up report send to its Administrators right after the upgrade. The
  deployment runbook gives both queries.
- **If the migration refuses.** Its own changes are rolled back, but the
  migrations before it in the release are committed, and the previous
  release refuses a schema newer than its own. So restore the pre-upgrade
  backup with the previous release, as
  [production upgrades](#production-upgrades) allow, let the send finish,
  and upgrade again. The precheck exists to avoid this.
- **If `upgrade-reports` fails after the migration.** Fail forward: the
  migrated schema no longer admits digest writes, so the previous release
  cannot send its digests. Fix the cause and repeat the run, whose
  conversion step resumes; only a catastrophic failure restores the
  pre-upgrade backup with the previous release, as
  [production upgrades](#production-upgrades) allow.
- **The digest retirement.** Migration 0171
  ([#1834](https://github.com/epiphany40223/parishkit/issues/1834);
  [database functions](../report-emails/spec.md#database-functions))
  drops the digest kinds and the digest write functions. It refuses, naming
  the count, while any schedule definition is still a digest, so upgrade
  to it only from a release whose conversion has already run. The release
  helper refuses to release a tree with the retirement file (0171) unless the
  previous release already had the conversion's (0161)
  ([operator scripts](../../../guides/stewardship-operator-scripts.md#releases)),
  so the two never ship in one release. The scripted
  upgrade checks this in its step 1, before it stops anything: when the new
  image has the retirement file (0171) and the database has not applied
  the conversion's migration (`stewardship_reports.0041`) or still has a
  digest definition, it refuses with nothing changed. Deploy the
  conversion's release first (its run includes `pk-stewardship
  upgrade-reports`), then the later one. If the migration refuses anyway,
  the migrations before it (the conversion's 0161 and any later one up to
  the one that refused) may already have committed in the same run: do
  not run the conversion on that database; restore the
  pre-upgrade backup with the previous release, as
  [production upgrades](#production-upgrades) allow, upgrade to the
  conversion's release first, and then to the later one.

### Offline bootstrap profile

The `bootstrap` Compose profile is an explicitly operator-invoked, one-shot
provisioning command, excluded from ordinary service startup and never callable
from the web UI, scheduler, or task queue. It is the initial-provisioning
exception to online installer-only write authority, not a general configuration
repair or credential-rotation interface. Both bootstrap phases run before
web, workers, scheduler, installers, and proxy start; PostgreSQL and Valkey may
run for readiness checks, migration, and initial database materialization.
The deployment startup workflow must enforce mutual exclusion between
bootstrap and online application services, including concurrent start attempts,
without granting bootstrap Docker-socket access.

Use a dedicated one-shot service identity with operator-provisioned ownership
and restrictive file/directory modes. Its write mounts are limited to the
deployment-config target, the Stewardship-authority directory, and separately
enumerated credential target subdirectories for initial installer handoff keys,
Django signing/general-encryption keys, Family-code MAC keys, email-link
public/private keys, and the metrics bearer credential. Mount existing Google
OAuth and database credentials individually read-only as needed; these are
operator-provided inputs, not permission to rewrite unrelated credentials.
Any startup-interlock storage must likewise be narrowly scoped. Do not mount
the whole config or credentials tree, broad host paths, campaign files, or a
Docker socket. Honor configured path overrides and final consumer ownership;
never relax permissions to accommodate provisioning.

Pre-migration provisioning requires no application tables. After migration,
bootstrap may import only the initial configuration/Admin marker into the
empty application database. Matching partial provisioning can be resumed
idempotently; nonmatching existing configuration/key material or an already
configured/restored deployment is refused without overwriting it. Remove the
one-shot container after completion; its write mounts are never inherited by
online services. Test the rendered mount/identity boundaries, offline startup
interlock, partial-run recovery, nonmatching-input refusal, and both bootstrap
phases in local and production Compose configurations.

### Offline Admin-access recovery

`pk-stewardship recover-admin` is a separate operator-only command for loss of
usable Google Admin access, including account rename or deactivation. Invoke
it explicitly through an `admin-recovery` one-shot Compose profile with host
operator authority; it is absent from ordinary startup and cannot be invoked
by a web route, task queue, or scheduler. It creates no application session,
password, recovery token, or alternate authentication provider. An operator must
independently establish the parish's authorization to grant the replacement
Google email; the command does not claim to verify account ownership offline.

Stop web, all workers, scheduler, online installers, and proxy before recovery.
Use the same deployment-wide offline/startup interlock as bootstrap, including
concurrent start exclusion; PostgreSQL/Valkey may remain running. This profile
runs the existing config-installer implementation with its service identity
and narrow authority-directory write mount, not a second general-purpose YAML
writer. Mount only deployment configuration and required database credentials
read-only plus narrowly scoped interlock storage. Grant no credential-target
write mounts, whole-directory secrets, provider/token private keys, campaign
files, or Docker socket. No online service gains this command's operator
authorization; bootstrap retains its empty-deployment-only behavior.

Require an initialized, supported database and matching active YAML/database
configuration. An unresolved configuration installation or mismatch must be
recovered through the existing installer protocol first, never overwritten.
One mismatch is that protocol's own unfinished step and never blocks
recovery: a manifest naming the candidate of a request whose activation was
refused and recorded as failed (such as a users upgrade SQL refused), over
that request's base. Another is a users upgrade interrupted between its YAML
switch and its activation, the database still on its base: recovery records
that upgrade failed. In both cases recovery selects the base manifest again
before it begins, and its preview shows that base (#952).
The command displays deployment/parish identity, current Administrator users,
the exact normalized target email, and a minimal diff. Require a named
operator, reason, and explicit confirmation of deployment identity and target
email; unattended invocation must supply equivalent explicit confirmations,
never default to yes. The permitted patch only raises the
[user](../admin-portal/spec.md#portal-user-management) with that address to
Administrator, or creates that user as an Administrator when absent (its Name
is `--name` when given, otherwise the email's local part). An existing user
keeps its Name, so a different `--name` is refused, by the preview as by
recovery itself; a resumed operation previews the Name its stored request
gives. Raising a Staff user who has the
[Family pledges designation](../spec.md#family-pledges-designation) also takes
its `pledges` key off, since only Staff may carry it and an Administrator holds
the designation by role; the database accepts that second change only for a
user who has the key in the request's base configuration
([#3720](https://github.com/epiphany40223/parishkit/issues/3720)). Preserve every
other user, all existing Administrators, and all unrelated configuration.
Account rebinding, removal, or general configuration edits are not accepted;
removal of an obsolete Admin is a later normal authenticated action.

Create a tagged operator-recovery ConfigurationChangeRequest and apply a new
immutable YAML version through the same base-digest, schema-validation,
prepare/manifest/activation, and crash-recovery protocol as the installer.
Its authority is the explicit offline operator workflow, not a fabricated
PortalUser or bypass flag accepted by ordinary configuration APIs. Repeated
execution/resume of one recovery operation is idempotent and cannot emit
duplicate grants/events. Preserve prior configuration and audit history.

Matching database activation also revokes all administration-portal sessions
and pending administrative OAuth state, records a parish-owned
audit with operator identity/reason, target, operation ID, and before/after
digests/roles, and creates a persistent unacknowledged security event. Queue
operational notifications to preexisting Admins and the replacement address
under normal notification/routing policy; the offline command sends no email
itself and delivery failure cannot erase the audit or roll back recovery.
Family sessions, campaign state, submissions, and purge/restore/other admission
gates remain unchanged. A failed/interrupted activation stays fail-closed and
resumes by operation ID; never report success until YAML/database digests and
the session revocation/security event agree.

After removing the one-shot container and restarting services, the replacement
Admin must complete ordinary Google authentication. The runbook verifies that
login and reviews the security event before any obsolete access is removed.
This workflow cannot repair a Google outage, inaccessible database, or missing
required configuration/credentials; report those blockers without weakening
authentication or clearing maintenance gates.

### Download capacity and timeouts

Deployment YAML defines a finite guarded-download cap, bounded download pool,
and separate finite connection budgets for interactive traffic, background
services, and operator/recovery work. Follow the default cap and admission
behavior in [campaign read guards](../data/spec.md#campaign-read-guards).
Download pool capacity may not exceed its admission cap or spill into other
pools. Every database login's connection limit, added up, must fit the
database server's connection limit with room for the operator, as
[database connection limits](#database-connection-limits) defines. Each non-download class retains
positive dedicated headroom sized and load-tested for its configured worker
concurrency and the architecture's reference load. Downloads must also leave
web execution capacity for interactive requests; limiting database connections
alone is insufficient if streaming occupies every web worker/thread.

Startup/deployment validation rejects an inconsistent pool, process, database,
or timeout budget. The admission cap remains deployment-wide during scaling,
restarts, and rolling upgrades; a per-process semaphore alone is insufficient.
Expose active downloads, busy rejections, pool utilization, and guard timeouts
without recording downloaded data.

### Database connection limits

Each database login's connection limit is what its service can open at
once, and nothing more (#2333). `RuntimeBudget.login_limit` defines them and
`database_provisioning.role_limit` sets them; with the default budget
(which Production uses):

| Login | Limit | What it can open at once |
| --- | --- | --- |
| web | 32 | 2 processes × (8 request threads + 3 observers: readiness, metrics, authentication health) = 22, plus 10 spare (`web_spare_connections`) for `pk-admin` sessions, the Testing load check's readers and [`/status`](#status-for-an-outside-monitor)'s read (at most one per process, for a moment). The load check leaves two for each process free, for that read and a timeout's log entry |
| download | 4 | 2 processes × a pool of 2 |
| worker, mail dispatch | 6 each | 2 consumer processes × (task, lease renewal, timeout log) |
| scheduler, config installer, 12 credential installers | 2 each (28) | the loop's connection plus its timeout log |
| migration, bootstrap, admin recovery, off-site uploader | 2 each | Django plus the timeout log |
| backup | 5 | a running backup's Django and `pg_dump` (2), a scheduled run waiting up to 30 minutes for the backup lock (1), a request-mode poll (1), and a timed-out wait's timeout log (1) |
| inspection | 3 | [inspection sessions](#database-inspection-login) |
| **Total** | **92** | |

Compose stops a container before it starts the replacement, so two
generations of a service are not budgeted to hold connections at the same
time. PostgreSQL can still keep a killed process's backend until its
current statement ends (`client_connection_check_interval` is off), so for
that short time a replacement can be refused a connection (53300). Web's
spare connections absorb it; a download replacement may answer busy until
the old backend ends.

The rule: every non-superuser login in the cluster (this deployment's logins
at these limits, and any other login at its own) must fit outside
PostgreSQL's superuser-reserved slots (`superuser_reserved_connections` plus
`reserved_connections`), and the operator's `operator_connections` (8) must
fit on top of them. With `max_connections` 100 and 3 reserved, 5 ordinary
slots stay free of every login, so the operator has 8 in an incident even
when every service is at its limit. A non-superuser login without a limit is
refused. Deployment loading checks the budget's own total. `database-roles`
and `database-grants` check the live server and refuse before any change
with a stable code in the message, `connection_budget_exceeded` (with the
total, the maximum and the reserved slots) or `unlimited_login`. The
upgrade check answers the same refusal as a sentence instead of `t` or `f`,
so the scripted upgrade refuses in its step 1, before anything stops.

PostgreSQL also runs with `max_locks_per_transaction` 512, not the
default 64 ([#2625](https://github.com/epiphany40223/parishkit/issues/2625)).
Its shared lock table holds that many entries for each backend slot
(`max_connections` 100, `autovacuum_worker_slots` 16,
`max_worker_processes` 8, `max_wal_senders` 10 and PostgreSQL 18's two
special workers, the autovacuum launcher and the slot sync worker: 136),
and one transaction may use all of it. A same-host restore's
one-transaction load drops and recreates the whole schema and holds a lock
on every object until it commits: 17,735 on PostgreSQL 18.7 with the
schema of #2625 (10,776 for the drop, the rest for the reload; a load into
an empty database needs about 7,000), more than the default's 8,704. 512
gives 69,632, nearly four times the need, for 24 MB more shared memory
(`shared_memory_size` 174 MB instead of 150 MB). The count grows with the
schema (each release's migrations), not with data: the schema has no
partitions or per-campaign objects. A PostgreSQL test checks that twice
the drop set fits the rendered table at least twice over. A deployment
picks the setting up in the upgrade's full stop (above), and `pk-restore`
refuses before anything stops when the running PostgreSQL has less. A
replacement or drill restore of a set from before #2625 starts PostgreSQL
from that set's rendering, at 64; its load into an empty database fits
(the backup runbook's step 6 says how to raise it anyway).

`max_connections` stays at 100. A busy backend can use about 20 MB (its own
memory plus `work_mem` for each sort or hash), so 100 is about 2.35 GB at
worst with shared buffers and autovacuum. 150 would be about 3.4 GB, nearly
all the free memory on the 8 GB host, at the busy moment the limits exist
for, and would need a PostgreSQL restart.

A release that changes a limit changes it in `database-grants`: an existing
login whose other attributes all match provisioning gets `ALTER ROLE …
CONNECTION LIMIT`; any other difference is still refused, never repaired.
The migration login checks its own limit when it starts, so the upgrade runs
`database-grants --limits-only` before its migration (deployment runbook,
[connection limits](../../../guides/stewardship-deployment-runbook.md#connection-limits-2333)).
Lowering a limit ends no session that is already open.

### Kept mail connections

Each mail-dispatch consumer keeps its task connection (one of its three
budgeted connections) open between messages (#365); every other service
closes its connection after each task. A kept connection is not reused once
it is 5 minutes old, and it may stay open, idle, until the consumer's next
message, which then reconnects. It is closed at once instead after a failed
message, an open transaction or a database error. Before each message, and
again after SMTP before the outcome is recorded, a consumer drops a kept
connection that no longer answers (one `SELECT 1`, as the installers do
since #639), so a PostgreSQL restart costs a reconnect, not a failed or
uncertain message. TCP keepalives on the mail login's connections let the host notice
a dead peer on an idle one.

If the database drops out while an outcome is being recorded, the consumer
still holds the mail service's answer. It tries again once a second for up to
30 seconds, with no lock held and nothing sent again (#4097). That is longer
than a restart of PostgreSQL normally takes, and shorter than what is left of
the claim: about 40 seconds of a single Task's 60-second lease, and at least
150 of a batch's 240. It also fits the 90 seconds of the liveness probe. The
first loss leaves one WARNING in the process log (`task_failed`). An outcome
that still can't be recorded is recovered as `delivery_unknown`, as after a
crash. The same holds for every email the site sends, test emails included,
and for Slack alerts. A test email's answer counts only until its own
deadline, 30 seconds after its submission; stored later, it is
`delivery_unknown`. The Slack test of the setup wizard and the mailbox check
of a halted sender don't wait: whoever asked for one asks again.

Operators should expect:

- **Connection count.** At rest, `pg_stat_activity` shows two idle sessions
  for the mail login (one per mail consumer) that used to close after each
  message. This is inside the login's limit of six and the background
  budget, which already counted the task connection.
- **Cutting off the mail login.** Because a session survives `ALTER ROLE ...
  NOLOGIN`, run `ALTER ROLE pk_stewardship_mail_dispatch NOLOGIN`, then
  `pg_terminate_backend` each of its sessions. The consumers' next
  reconnect is then refused. Before #365 a session ended within one
  message.
- **Why 5 minutes.** The age bounds how long a session runs between
  PostgreSQL login checks (the connect-time role and superuser refusal in
  `accounts/credential_database.py`). A restart or a terminated session is
  already handled by the unanswered-connection check above, so the age does
  not need to be short for liveness. Five minutes keeps the login checks
  frequent while a send reuses each session for a few hundred messages.

The [Family mail dispatch guide](../../../guides/stewardship-family-mail-dispatch.md#two-mail-consumers)
covers the mail consumers.

For the dedicated download connections, set a finite
`idle_in_transaction_session_timeout` longer than the total download deadline
but shorter than the web container's stop grace. With the
five-minute download and six-minute stop defaults, it is five minutes 30
seconds. Any applicable
database transaction/session, application, or proxy timeout must likewise allow
the declared download lifetime; do not globally disable database hardening for
other traffic. The application still enforces the hard total response deadline
and closes the stream/transaction; idle timeouts are only a fallback, not the
continuous-transfer time limit. Guard-connection loss aborts the response.
Validate these relationships when overriding any deadline or scaling services.

## Backup

The [v1 launch scope](../../../plans/stewardship/v1-launch.md#reduced-for-v1)
reduces this section for the first live campaign: the
[v1 backup](../../../guides/stewardship-backup.md) is an operator-run
one-shot profile that seals a `pg_dump` and the configuration, credentials
and media trees to a human-held key, records each completed run, raises the
overdue incident below, and admits configured upgrades behind a recent run; the
off-host copy is the operator's own job or the optional
[copy to Google Drive](../../../guides/stewardship-backup-runbook.md#off-site-copies-to-google-drive)
an Administrator configures in the portal (made by the dedicated off-site
uploader since its contract release, #235, so the backup profile, which
reads the whole credentials tree and all database data, no longer has the
application egress v1 accepted for it), and the
consistent manifests, isolated backup-worker routing and revalidation
described here, a [separate secret escrow](#secret-escrow-recovery-verification)
and staged key rotation are deferred past the launch. In their
place, an Administrator may replace the public key new backups are sealed to,
after proving they hold its private key, as the
[Admin portal specification](../admin-portal/spec.md#parish-and-integration-configuration)
describes under **Backup encryption key**; old private keys stay with the
operator until the backups sealed to them expire. The key itself, how it is
made and proved with `openssl`, and the sealed file format are below under
[Backup encryption key](#backup-encryption-key) and
[Sealed backup files](#sealed-backup-files).

The application provides a shared backup service invoked by the host's cron
or an operator command, or for a request an Administrator makes on the
[System health](../admin-portal/spec.md#take-a-backup-now) page. Each
invocation
creates one consistent backup set containing:

- PostgreSQL logical/custom-format dump and schema/version metadata;
- uploaded media/branding required by retained campaigns, and the
  [hosted file library](../hosted-files/spec.md#operations), which lives in
  the same media tree;
- deployment configuration plus every retained Stewardship YAML version and
  active manifest needed to match database configuration snapshots; and
- the credentials tree. The plaintext manifest names the key the set is
  sealed to, never a credential value.

Backups are encrypted before leaving the VM and transferred to an
operator-configured off-host target. Retention keeps 30 daily and 12 monthly
successful backups, every one from the last seven days and always the newest
14 sets; none of this is a setting (see the backup runbook's
[retention](../../../guides/stewardship-backup-runbook.md#retention)). Failure to complete a successful backup within 24 hours is
CRITICAL. Backup logs contain sizes/digests/durations, never contents/secrets.
A run that fails before its manifest leaves an untrusted set directory; a
later run removes such directories as it starts, under the backup lock,
keeping the newest for a day for inspection; the runbook's
[retention](../../../guides/stewardship-backup-runbook.md#retention) section
states the rules
([#2704](https://github.com/epiphany40223/parishkit/issues/2704)).

Each manifest records the fingerprint of the key its set is sealed to. The
operator keeps every old private key, and its copies, until every set sealed
to it has left retention on the host and in every off-host copy
([replacing the key](../../../guides/stewardship-backup-runbook.md#replacing-the-key)).

Backup creation uses PostgreSQL-supported consistency; copying a live data
directory is prohibited. A manifest has application version, schema migration,
database-snapshot instant, files, and cryptographic digests. Partial uploads
never appear as successful backup references. In v1 the manifest records the
application version, the provisioning record's image reference and the
applied `(app, name)` migration set, read in the backup's own session under
the shared startup lease
([#608](https://github.com/epiphany40223/parishkit/issues/608)).

The files are archived after the dump, so the set's configuration and
credentials could be newer than its database. A run therefore needs both
trees unchanged from before its dump to the end of its archive. When a file
in either disappears or changes, the run starts again
([#3805](https://github.com/epiphany40223/parishkit/issues/3805)): at most
twice, then it fails like any run that misses a file. It makes the dump
again too: the archive repeated alone would hold the change that
interrupted it beside a database that does not know it.

Unchanged files are not enough for a setting: a save selects its version in
`active.yaml` and activates it in the database about a second later, and a
restored site refuses a selected version that is not its database's active
one, even when that database has it prepared. Before each dump the run
therefore compares the version ID `active.yaml` names with the database's
active one, which the backup login may already read, and waits up to 30
seconds (`backup.VERSIONS_WAIT_SECONDS`) for them to agree. A site where
they still differ (initial setup, an interrupted save, damage) is backed up
as it is. After the archive the run compares both IDs with those it started
from, and a difference starts it again like a changed file. What stays open
is an interrupted save that outlasts the wait and the whole pass: its set
holds the same disagreement as the site. A restore of such a set, or of one
made before this rule, is repaired by hand: the operator makes `active.yaml`
name the restored database's active version, never the reverse. A set whose
save already stands at `yaml_activated` (initial setup's, or one made by a
release before #4091) is not repaired, because that release's installer
could then finish neither that save nor a later one; another set is restored
([runbook](../../../guides/stewardship-backup-runbook.md#when-the-settings-file-and-the-database-disagree)).

The archive is sealed into the set only once it is whole. Each restart is
an INFO `task_failed` line in the process log naming the tree, never the
file or the version: `backup_restarted_config_changed` or
`backup_restarted_credentials_changed`. It comes 15 seconds before the next
pass, so that one key replacement's bursts of writes do not use up both.
The waits, and every pass but the last archive, count against the one dump
limit, and a restart is made only when what is left would fit its waits and
another pass as long as the last. A media file that disappears is left out,
as online services write media at any time.

No backup starts during an upgrade's offline work
([#3622](https://github.com/epiphany40223/parishkit/issues/3622)). The
*upgrade lock* is a `flock` on the deployment's configuration directory,
which the backup worker has mounted read-only and nothing else locks. The
upgrade's host half (`tools/stewardship-upgrade-host.sh`, run by the
scripted upgrade and by the updater) holds it exclusively from just after
its own pre-upgrade backup to the end of its run. Every backup takes it
shared, without waiting, before it touches the database or the startup
interlock, and keeps it until it has let the interlock go, so a backup
never holds the interlock when the upgrade's offline commands take it.
When an upgrade holds it, a scheduled backup does not start and logs
`backup_skipped_upgrade` at INFO (the next scheduled run backs up as
usual, and the upgrade's own backup, made at its start, stands in for
the skipped one), and a requested backup stays waiting, as it does for
any held lock; since an upgrade usually outlasts a request's 30 minutes,
a request made during one usually lapses. A configuration
directory that cannot be opened refuses the backup. The host half's side,
and why no other overlap needs anything, are in the host-tooling
specification's
[Stewardship module](../../host-tooling/spec.md#stewardship)
(**Backups during a change**).

The web process never receives backup credentials or performs the backup
inline; `backup-worker` reads the existing credential reference. Verification
failures are recorded durably with sanitized diagnostics; no backup
credentials or decrypted contents are returned to the web process.

### Backup encryption key

Every backup is sealed to one ML-KEM-1024 public key whose private key the
parish keeps on its own computer, away from the server
([#2548](https://github.com/epiphany40223/parishkit/issues/2548)).
ML-KEM-1024 is the post-quantum key-encapsulation mechanism of FIPS 203
and the one CNSA 2.0 specifies, so a sealed set copied today stays closed
to an attacker with a future quantum computer, which neither the X25519
key it replaces nor the RSA-4096 key first planned could promise (the
Administrator's decision of 2026-12-03, on #2548, after NSA's advice to
move to post-quantum cryptography at once; the wider inventory is
[#2583](https://github.com/epiphany40223/parishkit/issues/2583)). The
parish chooses a trusted person to make the pair (the **key maker**: its
IT administrator, or a technical volunteer who helps run the system), who
makes it, and proves they hold it, with the standard `openssl` command on
their own computer: never on the server, and never with the release image
(`pk-local`'s synthetic pair excepted, as the
[local environment](../local-environment/spec.md#operator-script) says).
The proof on the Admin portal's page runs in an Administrator's sign-in on
that computer, so a key maker who is not an Administrator does it with
one. **Never one holder.** The private key is shared with at least one
other trusted holder (for example the parish's IT administrator, when
someone else made it), so the parish never depends on one person to open
its backups. The release image
only opens sets (`backup-open`) and checks a public key
(`backup-key-check`). `backup-keygen`, `backup-prove`, X25519 keys and the
sealed-box format they used are removed, with no backward compatibility:
the release that brings this design opens no set of the older format.
What this design trusts, and what it does not, is in the
[backup key threat model](#backup-key-threat-model).

**The one-time switch (history).** The one deployment installed before
this design switched to the openssl key once, in an attended upgrade to
`stewardship-v1.37.0` (2026-12-04), which installed the new public key as
the `backup_data` file right after migration 0213 committed and ended
with a backup sealed to it; every set sealed to the X25519 key was then to
be deleted and the X25519 private key destroyed, with the risks the
Administrator accepted for that
([#2548](https://github.com/epiphany40223/parishkit/issues/2548); the
switch's design, deletion steps and accepted risks are in
[this specification as of that release](https://github.com/epiphany40223/parishkit/blob/stewardship-v1.37.0/docs/specs/stewardship/operations/spec.md#switching-to-the-openssl-key)).
Every installation after it uses the openssl key from the start. The code
only the switch used was then removed
([#2564](https://github.com/epiphany40223/parishkit/issues/2564)): no
upgrade installs or replaces a backup key, which stays the first
installation's and the Admin portal page's job.

**Supported `openssl` builds.** The key computer needs OpenSSL 3.5 or
newer, the first release with ML-KEM. The oldest build tested is 3.5.5;
3.5.0 to 3.5.4 are untested, and the [key form check](#backup-encryption-key)
after the making command catches a build that ignored `-provparam`.
Verified with throwaway keys
(2026-12-03): Homebrew's OpenSSL 3.5.10 and 4.1.1 on macOS, under both
`bash` and `zsh`, and the release image's OpenSSL 3.5.9 each made keys
that `cryptography` read, and opened challenges and key checks that
`cryptography` made, and `cryptography` opened what each build
encapsulated; OpenSSL 3.5.5 (Ubuntu 26.04) and 3.5.9 (Debian 13, Fedora
43) made the seed-form key. These cannot: macOS's
built-in `/usr/bin/openssl` (LibreSSL 3.3.6, "Algorithm ML-KEM-1024 not
found") and OpenSSL 3.0 to 3.4 (Ubuntu 24.04 has 3.0, also under WSL:
"Error initializing ML-KEM-1024 context"). An unsupported build fails
loudly like this; it never makes another kind of key. CI runs an interop
test in the release image between its `/usr/bin/openssl` and
`cryptography`, which bundles its own OpenSSL build.

- **Mac.** Homebrew's OpenSSL (`brew install openssl`, after installing
  Homebrew from brew.sh). Every Mac command names it as
  `"$(brew --prefix openssl)/bin/openssl"`, so the built-in LibreSSL never
  runs by mistake, as the Administrator asked: the **Mac form** of each
  command below is the form shown with every `openssl` replaced by that
  text, and nothing else differs. `brew --prefix openssl` prints the
  folder Homebrew installed the formula in (`/opt/homebrew/opt/openssl@4`
  on Apple silicon, under `/usr/local/opt` on an Intel Mac, whose browser
  also reports `MacIntel`), so one fixed text serves both kinds of Mac,
  and works even when Homebrew has not linked that `openssl` into its
  `bin` folder. It is not a shell variable, so each Mac command stays
  complete when copied alone; it costs about 50 ms for each `openssl` it
  names.
- **Linux.** A release whose `openssl` is 3.5 or newer, such as Debian 13,
  Ubuntu 26.04 or Fedora 43; the commands call `openssl`.
- **Windows.** Git Bash, with Git for Windows 2.51.0(2) or newer, whose
  release notes name OpenSSL 3.5 (3.5.9 in 2.56.1(2)); the commands call
  `openssl`. This route is documented but not yet tested on Windows.
  Command Prompt and PowerShell are not documented.

**Checking the version.** The first command, before any key is made, is
`openssl version` (its Mac form on a Mac). It must print `OpenSSL 3.5` or
later (`OpenSSL 4` included). Otherwise a newer build is installed first.
On a Mac: "command not found" for `brew` means Homebrew is not installed
(or its installer's "Next steps", which put `brew` on the `PATH`, were
not run): install it from brew.sh, open a new Terminal window, then `brew
install openssl`; "No such file or directory" alone means Homebrew's
OpenSSL is not installed: `brew install openssl`; an older version (an
un-upgraded Homebrew OpenSSL) means `brew update`, then `brew install
openssl`, which upgrades it. On Windows, `OpenSSL 3.0` to `3.4` means a
current Git for Windows; on Linux, a newer release or another computer.

**Fixed commands.** Every command in this design is fixed text: the Admin
portal's page, `pk-admin` and the backup runbook give exactly the same
characters, and only two things ever vary: the date in the folder name,
which the page fills in, and the challenge, which is data the Administrator
copies (or saves as a file), never part of a command. Each command has one
form per kind of computer: the Mac form differs only by how it names
`openssl` (above),
and the proof's commands differ by where they read the challenge. So an Administrator
can check any command the page shows against the runbook before running
it. Each **Copy command** copies a command without a line ending, so a
paste never runs on its own: the Administrator reads it in the terminal and
presses Enter.

**Making the pair.** In a terminal on the parish's own computer, run one
command, in one window (`YYYY-MM-DD` is today's date). It starts with a
bare `cd`, which goes to the user's home folder wherever the window is:
on macOS and in Git Bash on Windows that folder is not synced to a cloud
service by default, and the key folder must never be inside a folder that
is (such as iCloud Drive's Desktop and Documents, OneDrive, Dropbox or
Google Drive):

```sh
cd && (umask 077 && mkdir stewardship-backup-key-YYYY-MM-DD) && cd stewardship-backup-key-YYYY-MM-DD && (umask 077 && set -C && openssl genpkey -algorithm ML-KEM-1024 -provparam ml-kem.output_formats=seed-only > stewardship-backup.key) && openssl pkey -in stewardship-backup.key -pubout -out stewardship-backup.pub
```

Its five parts are joined by `&&`, so each runs only when the one before
it worked, and pasting it into an interactive shell behaves exactly as a
script would:

- `cd` goes to the home folder, so the key folder is always made there,
  even when the window was left in another folder.
- `mkdir` makes a new folder that only its owner can open (mode `0700`).
  It refuses a folder that already exists, and then nothing after it runs:
  the window is left in the home folder (the first `cd` ran) and no key is
  made. So running the command a second time, even from inside the key
  folder the first run made, stops here and never makes a second pair in a
  nested folder (verified in `bash` and `zsh`, with OpenSSL 3.5 and 4.1).
  The page says what to do when the folder exists: add `-2` to the folder
  name in both places and run it again. The same goes when `openssl`
  printed an error: the folder then holds no key, at most an empty
  `stewardship-backup.key`.
- `cd` goes into the new folder, where every later command runs.
- `openssl genpkey` makes the private key, `stewardship-backup.key`, an
  unencrypted PKCS#8 PEM file (`-----BEGIN PRIVATE KEY-----`, 172 bytes)
  that holds only the key's 64-byte seed, from which ML-KEM derives the
  whole key (FIPS 203). `-provparam ml-kem.output_formats=seed-only`
  chooses that form: without it OpenSSL writes the seed and the expanded
  key together (4,479 bytes), a form that `cryptography` 50.0.1, and so
  `backup-open`, cannot read (verified; it reads only the seed form). The
  seed form is also the one the IETF's ML-KEM key format recommends, and
  the smallest to keep. `umask 077`
  inside the parentheses creates it readable by its owner alone from the
  first byte (mode `0600`) and leaves the window's own umask unchanged.
  `set -C` (no clobber, in `bash` and `zsh` alike) makes the shell refuse
  to write over an existing file, so this part never replaces a private
  key, wherever it runs, which `openssl genpkey -out` would do without
  asking.
- `openssl pkey -pubout` writes the public key, `stewardship-backup.pub`,
  a PEM SubjectPublicKeyInfo (`-----BEGIN PUBLIC KEY-----`, 2,206 bytes in
  36 lines).

**Key form check.** Next, in the same window, one fixed command checks
that the private key is in the seed form, by its size alone, without
reading the key:

```sh
wc -c stewardship-backup.key
```

It must print `172` (`347` for the passphrase command below) before the
file name (verified with OpenSSL 3.5.10 and 4.1.1, 2026-12-03). OpenSSL's default
form, which `openssl` itself, the proof and the
[key check](#manifest-key-check) all read but `backup-open` cannot, is
4,479 bytes (about 4,660 with a passphrase), so a key made without
`-provparam`, or by a build that ignored it, is caught here rather than
at the first restore. Any other number means this pair is not used: the
page says to make a new one with `-2` added to the folder name. The
backup runbook's step for keeping the key runs the same check on each
kept copy.

Then, in the same window, the key's [fingerprint](#backup-key-fingerprint)
and the public key to paste. In a new window (the first one was closed),
these and the proof below start with the fixed command that goes back into
the key folder, with its own **Copy command**:

```sh
cd ~/stewardship-backup-key-YYYY-MM-DD
```

The fingerprint, then the public key:

```sh
openssl pkey -pubin -in stewardship-backup.pub -outform DER | openssl dgst -sha256 -r | cut -c1-16
cat stewardship-backup.pub
```

Both only read files in the key folder; in any other folder they print
"No such file" and write nothing. `-r` makes `openssl dgst` print the
digest first (it otherwise starts the line with `SHA2-256(stdin)=` and a
space), and `cut` keeps its first 16 characters. `cat` shows every line
from `-----BEGIN PUBLIC KEY-----` to `-----END PUBLIC KEY-----`.

On Windows, `umask` does not set Windows file permissions: the folder is
made under the user's own profile folder (Git Bash's home folder), which
other users of the computer cannot read.

**Passphrase (optional, not the default).** A key with a passphrase is
made by its own complete command, which differs from the one above only
inside the second parentheses: `genpkey` writes the unencrypted seed form
into a pipe, never a file, and `openssl pkcs8 -topk8` encrypts it with a
stronger passphrase derivation than `genpkey`'s own `-aes-256-cbc` gives,
keeping the seed form:

```sh
cd && (umask 077 && mkdir stewardship-backup-key-YYYY-MM-DD) && cd stewardship-backup-key-YYYY-MM-DD && (umask 077 && set -C && openssl genpkey -algorithm ML-KEM-1024 -provparam ml-kem.output_formats=seed-only | openssl pkcs8 -topk8 -v2 aes-256-cbc -iter 600000 -provparam ml-kem.output_formats=seed-only > stewardship-backup.key) && openssl pkey -in stewardship-backup.key -pubout -out stewardship-backup.pub
```

It writes `-----BEGIN ENCRYPTED PRIVATE KEY-----` (347 bytes), still the
seed form, protected with PBKDF2-HMAC-SHA-256 of 600,000 iterations and
AES-256-CBC, which `cryptography` 50.0.1 reads with the passphrase
(verified 2026-12-03 with Homebrew's OpenSSL 3.5.10 and 4.1.1 and the
release image's 3.5.9; review finding F10 on #2550). `genpkey`'s own
`-aes-256-cbc` would use only 2,048 iterations, which slows a guesser very
little. If `genpkey` fails, `pkcs8` reads nothing and fails too, so the
parentheses still fail and nothing after them runs. `openssl pkcs8` asks
for the passphrase twice when it makes the key, `openssl pkey` once more
when it writes the public key file, and `openssl` again in every later
command that reads the private key (the proof and the manifest's key
check), and `backup-open` needs it too. The passphrase must still be long:
at least five random words or 20 random characters, never a word or a
phrase from the parish. It protects
a stolen copy of the file, but a forgotten passphrase makes every backup
sealed to the key unreadable, exactly like a lost key, so it is kept with
the parish's recovery material as carefully as the key, never in the key
folder. The default is no passphrase: the key is protected by where its
copies are kept. A passphrase never appears on a command line or in an
environment variable: `openssl` prompts for it on the terminal (verified
on 3.5.10 and 4.1.1 under a pseudo-terminal, with standard input and
output both pipes, as in the proof's commands), the documented
commands never use `-passin`, and `backup-open` takes it as
[below](#sealed-backup-files). Whether Git for Windows' `openssl` can
prompt in Git Bash's window (without `winpty`) is untested, so on Windows
the page says to make the key without a passphrase until that is tested
([#2595](https://github.com/epiphany40223/parishkit/issues/2595)).

**Stored forms.** The public key is kept in two places, each in one exact
form:

- The `backup_data` credential file, installed by the operator at first
  installation, holds the PEM exactly as the making
  command writes it (the file `stewardship-backup.pub`, copied as it is).
  It is `RUNTIME_ROOT/credentials/backup_data/credential` unless the
  deployment YAML's `secrets` names another file for `backup_data`
  (`RuntimeLayout.credential`). Every rendered
  `RUNTIME_ROOT/config/services/backup-worker.yaml` names the file the
  backup worker reads, override or not, so the host half, the runbook
  and `pk-local` find it with
  `jq -er '.deployment.secrets.backup_data' RUNTIME_ROOT/config/services/backup-worker.yaml`,
  never by assuming the default.
- A key set on the Admin portal's **Backup encryption key** page is stored
  as the `public_key` setting of the key-less `backup_key` integration
  record: standard base64 (RFC 4648, padded, one line, no PEM lines) of the
  key's DER SubjectPublicKeyInfo (1,590 bytes), exactly 2,120 characters.
  The activation trigger's `decode(…, 'base64')` reads this form
  unchanged, so the key IDs it records are the fingerprints below.

**Lengths.** Every place a key, or something made from one, is kept or
sent, with its limit (the limits this design changes say so):

- the `backup_data` file: the PEM as `openssl` writes it, 2,206 bytes
  (2,242 with CR LF line ends); its readers take at most 64 KiB
  (`backup_sealing.MAX_KEY_FILE`, unchanged);
- the stored form, 2,120 characters: the configuration schema's own limit
  for this setting (`MAX_STORED_KEY`) is 2,120, its exact length (was
  1,024). The `stewardship_applied_integration.settings` column is `jsonb`
  with no length limit; the 2,048-byte settings limit in
  `stewardship_provider_context`'s triggers belongs to credential
  handoffs, which the key-less `backup_key` record never makes; a
  configuration's canonical document may hold 1 MiB;
- an admitted text: at most 4,096 characters (`MAX_PUBLIC_KEY`, was 2,048);
  the page's text area and `pk-admin` take up to 16,384
  (`backup_key.MAX_KEY_TEXT`, unchanged);
- the page's signed intent, which carries the pasted key: at most 8,192
  characters (`backup_key.MAX_INTENT`, was 4,096);
- the [challenge](#proving-the-private-key): 2,092 characters; the code:
  16; the code field's limit stays 200 (`backup_key.MAX_FIELD`);
- a sealed file's [header](#sealed-backup-files): at most 4,096 bytes
  (unchanged; about 2,200 used); a manifest: within the off-site uploader's
  64 KiB (the [key check](#manifest-key-check) adds about 2,150 bytes);
- every fingerprint: 16 characters (`stewardship_backup_run.recipient_fingerprint`
  is `varchar(16)`; the `backup_key_replaced` key IDs, the header's
  `recipient` and the manifest's `recipient_fingerprint` are the same
  16).

Tests carry the longest form through each of these: a configuration
request staged, applied and activated with the stored form, a page intent,
a sealed header and a manifest.

#### Admitted public keys

This is the one home of the rules for a public key; the
[Admin portal](../admin-portal/spec.md#parish-and-integration-configuration),
[Admin automation](../admin-automation/spec.md#secret-replacement)
and the UI conventions link here rather than restating them. One parser
admits a public key everywhere: the page (and so the command line, which
runs it), the `backup_data` file, `backup-key-check`, the upgrade
check and the configuration schema (which admits the stored form
only as that parser's own output). A text is admitted when all of these
hold:

- it is at most **4,096 characters** (`backup_key.MAX_PUBLIC_KEY`; an
  ML-KEM-1024 PEM public key is 2,206 bytes, 2,242 with CR LF);
- once its line endings are read as line feeds (a browser sends a text
  area's lines with CR LF) and the whitespace around it is removed, it is
  exactly one PEM block whose first and last lines are
  `-----BEGIN PUBLIC KEY-----` and `-----END PUBLIC KEY-----`, and whose
  other lines are standard base64 only (any line width; spaces and tabs at
  a line's ends, which a terminal copy may add, are ignored);
- the base64 decodes to a DER SubjectPublicKeyInfo of an **ML-KEM-1024**
  key (algorithm `id-alg-ml-kem-1024`, 2.16.840.1.101.3.4.4.3, with no
  parameters) with nothing after it, and the key encodes back to exactly
  the same bytes, so the server's fingerprint is the one `openssl` prints;
- the key passes FIPS 203's encapsulation-key check (every coefficient
  below q), which `cryptography` makes when it loads the key (verified: a
  key with a coefficient of 4,095 is refused).

Only public keys are admitted: a private key is refused outright, never
used to derive its public key, whatever its algorithm.

Anything else is refused, never stored, logged or shown back, with the
first of these that applies, in this order. The page shows the message at
**New public key** with the stable error code; `pk-admin` gives the same
words and code as `invalid` at `public_key`; `backup-key-check` prints
the message (it never sees `key_in_use`):

1. a text that contains `PRIVATE KEY` anywhere, in any case (as every PEM
   private key label does: `-----BEGIN PRIVATE KEY-----`,
   `ENCRYPTED PRIVATE KEY`, `RSA PRIVATE KEY` and the like, with any
   white space but a line's end between the two words, such as a no-break
   space; a public key's
   base64 never holds a space, so this never refuses a public key),
   whatever its length, checked first so a pasted private key always gets
   this message (`key_private`): "This is a PRIVATE key. Never paste a
   private key into any web page. It was not saved, but treat it as
   exposed: make a new key pair with the commands above and paste only its
   public key." The request's own size limit bounds the search (in
   `pk-admin`, the 16,384 bytes the command reads,
   [`backup_key.MAX_KEY_TEXT`](../admin-automation/spec.md#secret-replacement));
2. base64 without PEM lines, or inside PEM lines of any label, that decodes to
   a private key, plain or encrypted, of any algorithm (`key_private`),
   with message 1, also whatever its length: an ML-KEM-1024 private key in
   the seed form is 116 base64 characters, but in OpenSSL's other forms
   about 4,300 to 6,500, so this comes before the length. A damaged copy
   counts too: the base64 is read with white space anywhere, lost padding
   or the URL-safe alphabet, and lines that are not base64 (a terminal
   prompt) are skipped; and 64 bytes without PEM lines count as a private
   key, since the raw seed is 64;
3. longer than 4,096 characters (`key_too_long`): "This is too long to be
   a backup public key. Paste only the lines from -----BEGIN PUBLIC
   KEY----- to -----END PUBLIC KEY-----.";
4. one base64 line of 32 bytes, an old X25519 public or private key
   (`key_old_format`): "This is a key in the old format (one line of 44
   characters), which backups no longer use. If it is a private key, treat
   it as exposed. Make a new key pair with the commands above and paste its
   public key.";
5. more than one PEM block (`key_several`): "Paste one public key only.";
6. a PEM block with another label (such as `RSA PUBLIC KEY` or
   `CERTIFICATE`) or an OpenSSH `ssh-rsa` line (`key_other_format`): "This
   public key is in another format. Paste what cat stewardship-backup.pub
   prints: the lines from -----BEGIN PUBLIC KEY----- to -----END PUBLIC
   KEY-----.";
7. anything else that is not one whole, well-formed public key, including
   an ML-KEM-1024 key that fails the encapsulation-key check, as a
   damaged copy may (`key_incomplete`): "This is not one whole public key.
   Paste only the
   lines from -----BEGIN PUBLIC KEY----- to -----END PUBLIC KEY-----, those
   two lines included, and nothing before or after them (not the cat
   command or the terminal prompt)." It names both mistakes, since a copy
   from the terminal is as likely to take too much (the prompt or the
   `cat` line) as too little;
8. a public key of any other algorithm (`key_not_mlkem`): "This is an
   ALGORITHM key. Backups need an ML-KEM-1024 key, which the commands
   above make.", where ALGORITHM names what was found, from a closed list:
   RSA (the key the unreleased RSA design made), X25519 (the key backups
   used before, as a PEM), X448, EC, Ed25519, Ed448, ML-KEM-512,
   ML-KEM-768 or ML-DSA; any other algorithm gets "This is not an
   ML-KEM-1024 key. Backups need one, which the commands above make."; and
9. on the page and in `pk-admin` only, the key already in use
   (`key_in_use`): "This key is already the backup encryption key."

#### Backup key fingerprint

A key's fingerprint is the first 16 lowercase hexadecimal digits of the
SHA-256 digest of its DER SubjectPublicKeyInfo: the bytes the stored base64
form decodes to. It is the key's only name, and it is the same everywhere:
the page's Key in use, new key and review, `pk-admin`'s output, each
backup's JSON line and manifest (`recipient_fingerprint`), each sealed
file's header (`recipient`), the `stewardship_backup_run` row
(`recipient_fingerprint`), the key IDs in the `backup_key_replaced`
security event and its email, the output of `backup-open`,
`backup-key-check`, the manifest's
[key check](#manifest-key-check), and the `openssl` command above, which
prints it from the public key file (from the private key it is
`openssl pkey -in stewardship-backup.key -pubout -outform DER | openssl dgst -sha256 -r | cut -c1-16`).
Both need OpenSSL 3.5. Where only an older `openssl` is at hand, such as
a server running Ubuntu 24.04 (OpenSSL 3.0) or macOS's LibreSSL, the
fingerprint of a public key file as `openssl` wrote it comes from its PEM
body, which is the DER base64-encoded, without parsing the key:

```sh
sed '/^-----/d' stewardship-backup.pub | openssl base64 -d | openssl dgst -sha256 -r | cut -c1-16
```

(verified equal on OpenSSL 3.0.13, LibreSSL 3.3.6 and 3.5; it does not
check that the file is a key, which `backup-key-check` does). Host-side
steps never need ML-KEM from the host's `openssl`: the first installation
checks and fingerprints the key with `backup-key-check` in the release
image. Tests compute the `openssl` forms and the server's form for the same key and
compare them. An X25519 key's fingerprint was the first 16 hexadecimal
digits of the SHA-256 of its raw 32 bytes; records from before the
[switch](#backup-encryption-key) keep theirs, and the 16-character column
holds either.

#### Proving the private key

Before a new key is accepted, on the page or through `pk-admin`, the server
encapsulates a fresh secret to it and shows the encapsulation as the
challenge; the Administrator decapsulates it with the private key on their
own computer, with one fixed command that prints a short code derived from
the secret, and pastes the code back:

- **Challenge:** `cryptography`'s `MLKEM1024PublicKey.encapsulate()`
  gives a fresh 32-byte shared secret and its 1,568-byte ciphertext. The
  challenge is the ciphertext as one line of standard base64, 2,092
  characters, with no prefix.
- **Code:** the first 16 lowercase hexadecimal digits (64 bits) of
  HMAC-SHA-384 keyed with the ASCII label
  `pk-stewardship-backup-key-code-v3` over the shared secret, which is what
  the commands' tail `openssl dgst -sha384 -hmac
  pk-stewardship-backup-key-code-v3 -r | cut -c1-16` prints. The label is
  public; it separates this code from every other use of a shared secret
  (a sealed file's key comes from HKDF with another label,
  [below](#sealed-backup-files)). The public label is the HMAC key and the
  secret the message, the reverse of the usual roles, because `openssl
  dgst -hmac` takes its key on the command line, where a secret must
  never be; the code stays apart from the file key's HKDF-Extract, which
  keys HMAC with a zero salt instead. The server computes the code when it
  encapsulates, keeps only its keyed hash (Django's `salted_hmac` with
  SHA-256, replacing the SHA-1 default the X25519 proof used, as #2583
  found) in the signed intent beside the pasted key encrypted under a
  server key, and drops the shared secret at once: it is never stored,
  logged or shown. The intent expires after 15 minutes. A pasted code is
  read leniently: any case, with spaces and hyphens ignored, it must be
  exactly 16 hexadecimal digits.
- **Why a code, not the secret.** The Administrator never sees or sends a
  shared secret: what leaves the key computer is 64 bits of an HMAC of
  it, which is enough for a one-time online check that expires in 15
  minutes, says nothing about any other secret, and is always 16 plain
  characters on the terminal, whatever the challenge holds.
- **The challenge is data, the command is fixed.** The page shows the
  challenge line alone, captioned as copy only, with its own **Copy
  challenge** button, and one fixed command per kind of computer, each
  with its own **Copy command**. Since a command's **Copy command**
  replaces what the clipboard holds, the page has the Administrator paste
  the command into the terminal, in the folder that holds the private key,
  without pressing Enter, then copy the challenge (never pasting it), then
  press Enter
  ([Admin portal](../admin-portal/spec.md#parish-and-integration-configuration)):

  On a Mac, from the clipboard (Homebrew's `openssl`, named through
  `brew --prefix`):

  ```sh
  pbpaste | "$(brew --prefix openssl)/bin/openssl" base64 -d -A | "$(brew --prefix openssl)/bin/openssl" pkeyutl -decap -inkey stewardship-backup.key | "$(brew --prefix openssl)/bin/openssl" dgst -sha384 -hmac pk-stewardship-backup-key-code-v3 -r | cut -c1-16
  ```

  On Windows, in Git Bash, from the clipboard:

  ```sh
  cat /dev/clipboard | openssl base64 -d -A | openssl pkeyutl -decap -inkey stewardship-backup.key | openssl dgst -sha384 -hmac pk-stewardship-backup-key-code-v3 -r | cut -c1-16
  ```

  On Linux, or on any computer, from the line saved as `challenge.txt` in
  the key folder (on a Mac, its Mac form):

  ```sh
  openssl base64 -d -A -in challenge.txt | openssl pkeyutl -decap -inkey stewardship-backup.key | openssl dgst -sha384 -hmac pk-stewardship-backup-key-code-v3 -r | cut -c1-16
  ```

  The challenge is never placed inside a command: the shell never reads
  it, and `openssl base64 -d` turns it into bytes for `pkeyutl` only.
- **Verified behaviour** (OpenSSL 3.5.10 and 4.1.1 on macOS, 3.5.9 in the
  release image). `-A` decodes the line with or without a trailing line
  feed or CR LF, as a clipboard, a paste or a saved file ends it. With a
  passphrase, `pkeyutl` asks for it on the terminal while its standard
  input is the pipe. A wrong passphrase, a missing key file, or a
  challenge cut short or garbled so that it no longer decodes to exactly
  1,568 bytes makes `openssl` print an error, and the pipeline then
  prints the code of nothing, `b8d98e8c7a91e8a1`; the server recognizes
  that code and says `openssl` failed (`code_openssl_failed`). A wrong
  private key prints **no** error: ML-KEM decapsulation never fails (FIPS
  203's implicit rejection) and yields an unrelated secret, so the code
  simply does not match (`code_mismatch`). The same holds for a challenge
  changed but still of the right length (one character changed in the
  copy, for example): no error, another code, `code_mismatch`, whose
  message therefore names a changed copy as well as a wrong key. On
  Windows the page offers no passphrase yet ([above](#backup-encryption-key)).
- **No decapsulation oracle.** The server only compares the pasted code's
  keyed hash; it never decapsulates anything the Administrator sends, so
  the proof reveals nothing about the private key whatever is pasted, and
  a wrong code may be tried again against the same challenge until it
  expires.

#### Manifest key check

Each backup manifest gains two members: `key_check`, one line of standard
base64 of a fresh ML-KEM-1024 encapsulation to the set's key (2,092
characters), made only for this check, and `key_check_code`, the
[code](#proving-the-private-key) of its shared secret (16 hexadecimal
digits). Decapsulating `key_check` with a kept private key prints that
code, so any kept copy of the key (and its passphrase) can be checked
against any set, Docker-free, in the folder that holds the private key and
`manifest.json` (on a Mac, its Mac form):

```sh
tr -d '\r' < manifest.json | sed -n 's/^ *"key_check": "\([A-Za-z0-9+/=]*\)",*$/\1/p' | openssl base64 -d -A | openssl pkeyutl -decap -inkey stewardship-backup.key | openssl dgst -sha384 -hmac pk-stewardship-backup-key-code-v3 -r | cut -c1-16
```

`tr -d '\r'` first lets the command read a manifest whose lines end in
CR LF, as a copy through Windows may leave it; without it, `sed` matches
no line. The `sed` pattern matches `"key_check":` only, never
`"key_check_code":`. It relies on the manifest's layout, one member per
line, which the backup writes with `json.dumps(indent=2,
sort_keys=True)`; the manifest keeps that layout, and a test runs this
command's `sed` stage on a written manifest and pins it, so a later
compact writer fails the test rather than turning the check into the
failure code. The code it prints must equal the manifest's
`key_check_code`; `b8d98e8c7a91e8a1` means `openssl` failed (its error is
printed above), and any other code means the key is not the set's (the
manifest's `recipient_fingerprint` names the set's key). It checks the key copy only: the
manifest is plain text and anyone holding the public key can write a check
value, so opening the set's sealed files, as the restore drill does, stays
the proof that a backup is usable. The manifest keeps `version` 1, since its
readers (`restore-check`, `pk-restore` and the off-site uploader) ignore
members they do not use, and the check adds about 2,150 bytes, well inside
the off-site uploader's 64 KiB manifest limit. The check's shared secret
is used for nothing else, so its code in a manifest anyone may read
reveals nothing.

#### Backup key threat model

What the key design protects, and from whom:

- **The asset** is the private key, on the parish's own computer and its
  kept copies. The server, its operators' tools and the Admin portal hold
  only public keys, so a compromised server can stop new backups being
  readable (by sealing to another key) but can never open a backup.
- **Harvest now, decrypt later.** Sealed sets leave the host (Google
  Drive, the operator's copies), and each holds the database and the
  credentials tree, every keyring included, so one opened set opens
  everything else in it. Their confidentiality rests on ML-KEM-1024 (NIST
  security category 5), HKDF-SHA-384 and AES-256-GCM, none of which a
  quantum computer is known to break; the X25519 sets made before the
  [one-time switch](#backup-encryption-key) were to be deleted for this
  reason, with the residual risks accepted then.
  The 64-bit fingerprint is a name a person compares, not a security
  bound: making a second key with the same fingerprint takes about 2^64
  key generations (about 2^32 with Grover's search, each a key generation
  and a hash), and the server, the header check and the configuration all
  hold or compare the whole key.
- **The page supplies shell commands to the key machine.** The commands an
  Administrator runs next to the private key come from a web page. An
  attacker who controls the web application, or alters the page in
  transit, could show a command that copies or sends the private key, and
  such an attacker controls the whole command text, the date in it
  included. The defence is the comparison: every command is
  [fixed text](#backup-encryption-key), identical to the backup runbook's
  at the deployed release, so an Administrator compares what the page shows
  with the runbook before running it, and the honest page never puts
  anything it received into a command: the challenge is pasted or saved
  as data, which `openssl base64 -d` turns into bytes. Residual risk: an
  Administrator who runs a changed command without comparing it. Every
  honest command ends in `openssl dgst … -r | cut -c1-16`, so whatever a
  challenge holds, it prints 16 hexadecimal digits and nothing of the
  attacker's choosing; a changed command that dropped that tail would
  print the raw shared secret, which the comparison catches.
- **The manifest key check reads off-site data.** Its command decapsulates
  the `key_check` value of a `manifest.json` that may come from the
  off-site copy, which an attacker who can write there can change. `sed`
  passes only a value made of base64 characters (`[A-Za-z0-9+/=]`), so no
  other text of the manifest reaches `openssl` and the shell never reads
  any of it, and what prints is 16 hexadecimal digits, as for the proof. A
  changed value prints another code, which the comparison with
  `key_check_code` catches (an attacker who can change one can change
  both, so the check proves only the key copy); the restore drill's
  opening of the sealed files stays the proof.
- **A challenge cannot extract a secret.** The commands print only 64 bits
  of HMAC-SHA-384 of the shared secret under the code label. A sealed
  file's key is HKDF-SHA-384 of its own shared secret under another label
  and the file's header ([below](#sealed-backup-files)), so a file's
  encapsulation passed off as a challenge yields a code from which that
  key cannot be computed. The server never decapsulates what an
  Administrator sends (no oracle).
- **Implicit rejection.** ML-KEM decapsulation with the wrong private key,
  or of a changed encapsulation, does not fail; it yields an unrelated
  secret. So nothing relies on decapsulation to notice a wrong key: the
  proof and the key check compare codes, and `backup-open` compares the
  key's fingerprint with the header first and then authenticates chunk 0.
- **A pasted private key is never sent.** The browser refuses a text
  containing `PRIVATE KEY`, in any case, and then a text of bare base64
  (no PEM lines) longer than 44 base64 characters, the old one-line X25519
  key the server names (`backup_key.BARE_KEY_LIMIT`, was 736), before
  sending it, in this list's order. Every ML-KEM private key without its
  PEM lines is longer (116 characters in the seed form), and the server
  admits no bare base64, so the browser refuses no text the server would
  admit; the server
  refuses a private key before anything else (rules 1 and 2 above, a
  PEM label or its base64), whatever its length, and never stores, logs
  or shows back any refused text. The page's text area and `pk-admin`
  take up to `backup_key.MAX_KEY_TEXT` (16,384 characters), far more than
  any private key, so a bare-base64 private key reaches the server whole
  and is named as one, never cut short into an incomplete or overlong
  key.
- **The passphrase** is never on a command line or in an environment
  variable (`docker inspect` shows a container's environment, a process in
  it reads it from `/proc/1/environ`, and every child process inherits it),
  and never stored with the key; `backup-open` reads it from a prompt or a
  short-lived file ([below](#sealed-backup-files)).
- **A replaced key is announced.** An attacker with Administrator access
  could set a key they hold; the `backup_key_replaced` security event, its
  email to every Administrator and the `backup_key_changed` incident
  announce every change, as for the X25519 key.
- **Two OpenSSL builds.** The key computer's `openssl` and the image's
  `cryptography` (which bundles its own OpenSSL) must agree on ML-KEM-1024
  and its key formats; FIPS 203 fixes the algorithm, and the interop test
  in the image guards the formats.

### Sealed backup files

A sealed file (`database.pgdump.sealed`, `files.tar.sealed`) has format 3:

1. **Magic:** the six bytes `PKBK3` and a line feed. (`PKBK1` is the
   X25519 format of every release before #2548; `PKBK2` was the
   unreleased RSA design's, which only test deployments ever wrote.)
2. **Header:** one line of JSON and a line feed, at most 4,096 bytes with
   the line feed (about 2,200 used), written with sorted keys, no spaces
   (`separators=(",", ":")`) and ASCII only. It has exactly five members:
   - `version`: the integer 3;
   - `kind`: `database` or `files`, and nothing else;
   - `recipient`: the key's [fingerprint](#backup-key-fingerprint),
     matching `^[0-9a-f]{16}$`;
   - `chunk`: the integer 8,388,608 (8 MiB), and nothing else;
   - `encapsulation`: the ML-KEM-1024 ciphertext of a fresh
     encapsulation to the recipient, made for this file alone
     (`cryptography`'s `encapsulate()`, which draws its randomness from
     the operating system), as canonical standard base64 of exactly 1,568
     bytes (2,092 characters).
3. **The file key:** never written. It is HKDF (RFC 5869) with SHA-384,
   no salt, input keying material the encapsulation's 32-byte shared
   secret, and info the ASCII label `pk-stewardship-backup-file-v3`, one
   zero byte, then the SHA-384 digest of the header line (its exact
   bytes, line feed included), giving 32 bytes: an AES-256 key.
4. **Chunk 0:** the header line's SHA-384 digest again, sealed as a chunk:
   a frame of exactly 76 bytes (12 + 48 + 16). It confirms the key before
   any data is read, and tells a changed header apart from changed data.
5. **Data chunks 1 to n:** the plaintext in 8 MiB pieces. Each is sealed
   with AES-256-GCM (`cryptography`'s `AESGCM`) under the file key, with
   no associated data, and written as a frame: the 12-byte nonce, which is
   the chunk's position as a big-endian integer, then the ciphertext and
   its 16-byte tag. Every chunk but the last holds exactly 8 MiB (a full
   frame is 8,388,636 bytes); the last is shorter, and empty when the
   plaintext's length is a multiple of 8 MiB (an empty plaintext still
   writes one empty chunk), so the end of the data is authenticated.

**Why these choices.**

- **One encapsulation per file, no wrapped key.** ML-KEM is a
  key-encapsulation mechanism: it cannot encrypt a key the sender chose,
  only agree a fresh random secret with the holder of the private key. A
  fresh encapsulation for each file gives each file its own secret and so
  its own key, which is what the RSA design's random data key and its
  wrap gave, in one step and with nothing for a reader to unwrap.
- **ML-KEM-1024**, not a hybrid with X25519: CNSA 2.0 names ML-KEM-1024
  alone, the Administrator's guidance treats classical algorithms as
  suspect, and one algorithm keeps the commands, the parser and the
  formats to one key type. Its shared secret already depends on the hash
  of the public key (FIPS 203), so a key derived from it is tied to the
  recipient.
- **HKDF-SHA-384 over the header.** CNSA 2.0's hash is SHA-384. The
  shared secret is uniformly random and fresh, so HKDF needs no salt;
  its info binds the key to the whole header (the encapsulation, the
  recipient fingerprint, the kind, the chunk size and the version), so a
  header changed in any way gives another key and chunk 0 fails, and the
  label keeps the file key apart from the proof's code, which is an HMAC
  under another label. Hashing the header first keeps the info short
  and of fixed length.
- **AES-256-GCM** is CNSA 2.0's cipher and `cryptography` provides it, so
  one library does all the backup cryptography (the Administrator's
  decision 3 on #2548). Each key seals one file, so the position nonces
  never repeat under a key, and 8 MiB chunks are far below GCM's limits
  per key and per message.
- **Chunk 0 and the chunking are the RSA design's**, kept because they
  were reviewed: a short last chunk marks the end, the position nonces
  catch moved, missing or repeated chunks, and the end-of-file read
  catches anything appended.

As before, the encryption is anonymous: anyone holding the public key
can make a file that opens, so a set's origin is proved by the manifest
digest the backup records and the operator keeps off the host. The backup
format uses only `cryptography`; PyNaCl stays a dependency for the
application's other sealed boxes until they move off X25519 too
([#2583](https://github.com/epiphany40223/parishkit/issues/2583)).

**How a reader checks a file**, in this order, refusing at the first
failure:

1. the six magic bytes;
2. the header line, read without reading more than 4,096 bytes for it;
   it must parse as JSON, have exactly the five members, each matching its
   rule above, and encode back (sorted keys, no spaces, ASCII) to exactly
   the bytes read. **No header value is quoted in any refusal until all of
   this holds;**
3. the `recipient` against the key's own fingerprint, computed from the
   private key's public half;
4. the encapsulation: exactly 1,568 bytes, decapsulated with the private
   key, and the file key derived as above (decapsulation itself never
   fails, see [implicit rejection](#backup-key-threat-model));
5. chunk 0: a 76-byte frame whose nonce is position 0 and whose plaintext
   is exactly the header line's SHA-384 digest;
6. each data chunk: the reader fills each frame by reading until it is
   full or the file ends, uses its own position counter as the nonce and
   refuses a frame whose stored nonce differs; a frame shorter than a full
   one is the last. At least one data frame must follow chunk 0, since
   the writer always writes one: a read that gives fewer than 28 bytes
   (nonce and tag) for any frame, 0 bytes right after chunk 0 or right
   after a full frame included, is a truncated file, never an empty
   plaintext. Tests cover a file cut right after chunk 0;
7. **end of file:** after the last frame, the reader reads once more and
   refuses unless the file has ended, so no data can follow the last chunk
   unnoticed, however the reads were split.

**Which key a backup uses.** Each `backup-worker` run reads, before it
starts, the configured key (the `backup_key` record's stored form) when
the applied configuration has one, and otherwise the
`backup_data` file. If the source chosen does not hold an admitted key (a
missing file, a one-line X25519 key, a key of another algorithm such as
the unreleased design's RSA, a damaged value), the run refuses
before it writes anything: "ERROR: backup refused: the backup encryption
key is missing or in the old format; install a new key as the backup
runbook describes under "Installing the public key"", with the process-log
failure kind
`backup_key_unusable`. Before it exits it tries to record the CRITICAL
operational entry `backup_key_unusable` (schema `failure`), which, like
every CRITICAL entry, opens an incident and alerts at once, rather than
leaving the problem to the overdue rule a day later. The incident, of the kind
`backup_key_unusable`, [ends with the next finished
backup](../background-processing/spec.md#how-an-incident-ends). Migration 0213
(**Schema**, below) adds the entry to the backup worker's list in the
operational log's writer trigger, so the write is best-effort: on a
database without 0213 (or one the worker cannot reach) the trigger or the
connection refuses it, the process log says so, and the refusal and the
non-zero exit happen all the same. What System health and the
critical-problems banner show for it is the Admin portal's
[Backups tile](../admin-portal/spec.md#health-tiles) and
[banner events](../admin-portal/spec.md#health-problems-on-home-and-in-the-banner).

**Opening a set.** `pk-stewardship backup-open --key KEY --input SEALED
--destination NEW` runs in the release image, with Docker and no network,
as before. It reads one PEM private key, ML-KEM-1024 in the seed form the
making command writes: `PRIVATE KEY` or, with a passphrase,
`ENCRYPTED PRIVATE KEY`. A key `cryptography` cannot read, such as one
OpenSSL wrote in its default form with the expanded key, is refused with:
"This private key could not be read. backup-open needs the ML-KEM-1024
private key in the seed form the making command writes (172 bytes, 347
with a passphrase). A key that openssl genpkey made without -provparam
ml-kem.output_formats=seed-only still holds its seed and can be rewritten
in that form with OpenSSL 3.5 or newer, in its folder: openssl pkey -in
stewardship-backup.key -provparam ml-kem.output_formats=seed-only -out
stewardship-backup-seed.key (add -aes-256-cbc to keep a passphrase). If
that prints an error, the key holds no seed and cannot be rewritten:
delete the empty stewardship-backup-seed.key it leaves." (Verified: the
rewrite works on OpenSSL's default seed-and-expanded form; a key that
holds only the expanded key fails and leaves a 0-byte file. The
[key form check](#backup-encryption-key) keeps either from being
accepted in the first place.) A readable key of another algorithm:
"This private key is not an ML-KEM-1024 key." An encrypted key's passphrase comes only from a prompt
without echo when standard input is a terminal (`docker run -it`), or from
`--passphrase-file FILE` (its first line, without the line ending). FILE
is never kept with the key: the operator writes it just before the
command in a new private temporary folder (`mktemp -d`, mode `0700`,
outside the key folder and any cloud-synced folder), mounts that folder
read-only into the container, and deletes the folder right after the
command; the runbook gives the steps. There is no option that takes the
passphrase itself, and no environment variable: a container's environment
shows in `docker inspect` to anyone who can use Docker on the host, a
process in the container can read it from `/proc/1/environ`, and every
child process inherits it. Without a prompt or a file: "This private key
has a passphrase: run with -it to be asked for it, or give
--passphrase-file." A wrong one: "The passphrase does not open this
private key." The passphrase is never printed or logged. On success it
prints, as before, one JSON line with the `kind`, the plaintext's bytes
and SHA-256, and the key's `recipient_fingerprint`. It refuses, deleting
any partial output, each with one clear sentence that quotes no data
except a validated fingerprint:

- a file that starts with `PKBK1` and a line feed: "This backup was sealed
  in the older format, which this release cannot open." Nothing more is
  offered: there is no backward compatibility (the Administrator's
  decision of 2026-12-03, on #2548), and every such set was to be
  deleted after the [one-time switch](#backup-encryption-key);
- any other file that does not start with the magic, the unreleased RSA
  design's `PKBK2` included: "This is not a sealed backup.";
- a header that fails step 2 of the reader's checks: "The sealed backup
  header is malformed.";
- a key whose fingerprint is not the header's `recipient`: "The sealed
  backup is for the key with fingerprint FINGERPRINT, not this one." (the
  header's value, quoted only because step 2 admitted it);
- a chunk 0 that does not authenticate or is not the header's digest,
  which is what a changed header or encapsulation gives: "The sealed
  backup header is not the one sealed.";
- a changed byte, a missing, repeated or reordered chunk, a stored nonce
  that is not the frame's position, or any data after the last chunk:
  "The sealed backup failed authentication."; and
- a file that ends before its last, short chunk (right after chunk 0,
  right after a full frame, or inside a frame's 28 bytes of nonce and
  tag): "The sealed backup is truncated."

`tools/stewardship-ops/pk-restore` takes the files `backup-open` made
(`--database-dump`, `--files-tar`) and never reads a private key or a
passphrase; only the runbook's opening step before it changes.

**Checking a public key.** `pk-stewardship backup-key-check --public-key
FILE` runs in the release image with no database and no network, admits
FILE with the [admitted-key](#admitted-public-keys) parser, and prints one
JSON line with its `recipient_fingerprint`, or refuses with that list's
message. The first installation uses it before a key is installed.

**The upgrade check's key guard.** `upgrade-check` reads the installed
`backup_data` file and refuses to render, so the upgrade stops with
nothing changed, when that file is missing, cannot be read or holds no
admitted key: "ERROR: upgrade refused: the installed backup_data file
holds no usable backup encryption key; install one as the backup runbook
describes under "Installing the public key"". An upgrade never installs
or replaces a key; that stays the first installation's job and the
page's, with its proof.

**No older configured key.** The configuration schema admits only the
stored form for this setting, under every validation schema name, with its
own limit of 2,120 characters, the stored form's exact length (the
254-character limit of other text settings would refuse it). No older
form is admitted, neither the X25519 key's one base64 line (44
characters) nor the unreleased RSA design's stored form, so no reader
handles one: there is no backward compatibility (the Administrator's
decision of 2026-12-03, on #2548). A key set on the page before the
switch would be such a form, so the switch was made only on a deployment
where none was set. The RSA design's
form was only ever applied on test deployments, which are reset to a
snapshot from before it.

**Schema.** No table, column, credential name or configuration validation
schema name changes, and one constraint is widened.
`stewardship_backup_run.recipient_fingerprint`
(`varchar(16)`, `^[0-9a-f]{16}$`) holds the new fingerprints; the
`applied_integration.settings` JSON and the configuration documents have no
length limit that the 2,120-character stored form exceeds (the
[lengths](#backup-encryption-key) above). One constraint and one function
change, in frozen migration 0213 under the
[post-launch schema policy](#post-launch-schema-policy):

- `operational_event_safe`, the closed list of event names
  `stewardship_operational_log` admits, gains `backup_key_unusable`, the
  event of the CRITICAL entry above, so Python's event set and the
  database's stay equal. 0213 drops it and adds it again with 0187's list
  plus that name; `ADD CONSTRAINT` re-validates the existing rows, which
  the old list already admitted.
- `stewardship_operational_log_writer_v1()` lets
  `pk_stewardship_backup_worker` write the entry
  (`failure`, `backup_key_unusable`, `CRITICAL`) above, and nothing more.

The migration keeps each function's owner, `search_path`, grants and
security setting (repeating `ALTER … SECURITY DEFINER` for a function that
has it), and its DO block refuses unless the constraint's new list
(validated) and the new body are installed. As after any migration, the
previous release's upgrade check no longer answers `t` once 0213 has
committed, so its image-only rollback is refused; a test checks it. None
of this depends on the key's algorithm.

## Restore

In v1 the restore itself is the backup runbook's operator procedure,
[restore for real](../../../guides/stewardship-backup-runbook.md#restore-for-real):
the operator opens and checks the set and restores the database and files
with the host-side `pk-restore` (below), the normal way, or by hand when the
script can't run. The steps by hand end in the same state and mark the schema
with the script's comment, which `database-grants --after-restore` asks for.
(A set whose image has no `restore-begin` gets `by-hand` in place of
`pk-restore` there, since no review will follow.) A test holds both to the
same set of application and Docker commands, not to their order
([#3800](https://github.com/epiphany40223/parishkit/issues/3800)). What was
recorded after the backup began is lost, so before the load `pk-restore`, or
the operator in a restore by hand,
[lists the Families that submitted since](../../../guides/stewardship-answers-after-backup.md)
with a read-only query, and the office asks them to submit again after the
release ([#4222](https://github.com/epiphany40223/parishkit/issues/4222)). So the
two restore modes and their automated precondition checks
below are not application commands, and the
restricted maintenance queues are named and consumed (`jobs/queues.py`), but
nothing routes work to them yet (v1 launch scope,
[cut item 2](../../../plans/stewardship/v1-launch.md#cut-from-v1)). What
the application does provide is the compatibility check and comparison
below, `restore-begin` and its restore gate, the held-email review and the
[restore release workflow](../admin-portal/spec.md#restore-release)
([#537](https://github.com/epiphany40223/parishkit/issues/537)).

Restore is operator-driven and unavailable as an ordinary web action. It has two
explicit modes. Empty-target restore is the default and refuses any existing
application data. In-place disaster recovery requires application downtime, an
explicit replace-existing option, exact target identity and backup selection,
and a separate destructive confirmation; it never infers permission from a
non-empty target.

The credentials come from the backup set itself, and the database,
configuration, credentials and media are always restored from one set. Before
restoring anything, the operator compares the manifest's digest with the one
recorded when the backup was made, then opens the set with the private key it
was sealed to and checks each file's digest. Without that key the set cannot
be restored.

In v1 the application/schema compatibility check is the read-only
`pk-stewardship restore-check`, run in the target image with no database
before anything is restored: it compares the set's migration set (from its
manifest, or for older sets from its decrypted dump's `django_migrations`
rows) with the image's migration files, exits 0 on an exact match and 3 on
a mismatch, and for every gap names the set's own image (`use_image`; null
for a set from before the manifest recorded it). A set is never
restored into a release that cannot take it: the operator re-installs the
release that made it, the one `restore-check` names, and restores with that
release (the Administrator, on
[#2548](https://github.com/epiphany40223/parishkit/issues/2548)). One gap
exits 4, `swap_pending`: a set that a repeated deploy took under this same
release after its migrations had stopped partway, so that it lacks only the
users swap or its dependents (#952). Only such a set could restore under this
image, into the same half-migrated state, but neither `pk-restore` nor the
backup runbook's steps by hand can finish that yet
([#3871](https://github.com/epiphany40223/parishkit/issues/3871)); the set to
restore is the one from before the update.
An ordinary set of an older release usually lacks nothing else either, since
nearly every later migration depends on that swap, but the manifest's
`application_version` is not this image's, so it exits 3
([#3728](https://github.com/epiphany40223/parishkit/issues/3728)).

When the Administrator considers restoring a set onto a release with another
schema, `pk-stewardship restore-compare` reports, value-free, how the set's
schema differs from the target image's: it loads the set into a scratch
PostgreSQL server that must hold no database of its own (never the
deployment's cluster), migrates a second with the image and copies it
through the same dump and load into a third, and compares the set's catalog
with that copy's: migrations, tables, columns (type, nullability, default,
identity, generated, collation), constraints, indexes, function
definitions, triggers, row-level security, views, sequences, table storage
options, domains and enums (owners, privileges, other schemas and
extensions excepted). It transforms nothing; any plan built on it
needs the Administrator's approval, the full verification pass and a fresh
backup, and never changes a Family credential (see the runbook's
[Comparing a set with another release](../../../guides/stewardship-backup-runbook.md#comparing-a-set-with-another-release)).

A restore onto the deployment's own host can be run by the host-side
`tools/stewardship-ops/pk-restore`, which follows the runbook's steps in
order, refuses before anything stops unless the deployment UUID, the set's
digests and `restore-check` all agree and the running PostgreSQL has at
least the rendered `max_locks_per_transaction` (its step 6 load needs it,
[#2625](https://github.com/epiphany40223/parishkit/issues/2625); a Compose
file that renders no value is not checked, and a replacement host is checked
only in step 6), never
deletes a replaced tree, and
stops for the Restore review (see the runbook's
[Scripted same-host restore](../../../guides/stewardship-backup-runbook.md#scripted-same-host-restore)).
A run that died with `config` moved aside and the set's not yet in place is
resumed with `--from 4`
([#3728](https://github.com/epiphany40223/parishkit/issues/3728)). It moves
the newest moved-aside `config` back first when that is this deployment's, and
otherwise moves nothing and says what to do by hand. The extracted files are
flushed to disk before the first tree is moved. When PostgreSQL does not run,
the refusal prints the commands that start it.
A run killed outright in step 4 leaves its staging folder in the runtime
root, an unencrypted copy of the set
([#3799](https://github.com/epiphany40223/parishkit/issues/3799)). `plan` and
every run name what they find there. A run removes it once it holds the
off-site copy lock, which every run holds while it has such a folder. The
runtime root belongs to the site's own user, so the run removes only a real
folder with the exact name it makes, of the user that runs it (step 4 gives
away the contents, never the folder) and on the root's filesystem. It leaves
anything else alone, says why, and goes on. Step 1's stop is limited to the
longest stop grace the deployment renders, and six minutes more.
The checks of a new host, and of a set whose manifest lists no migrations
(from before #608), read a copy of the decrypted dump
([#3983](https://github.com/epiphany40223/parishkit/issues/3983)). It lies in
the runtime root, in a `.restore-dump.*` folder of its own that stays the
script's, mode `0700`. Only the file is given to the containers' user, and only
the file is mounted, read-only, into the two offline containers that read it.
The run refuses first when the root lacks room for it, and every end that the
script can catch removes it. The next run names and removes what a killed one
left, under the same conditions as the staging folder. Every run holds a lock
on the runtime root itself from before its checks to its end. It takes that
lock before any other and never waits for it, so a second run refuses at once
and changes nothing, and it cannot deadlock with an update or an off-site copy.
After a run is killed, a call that reads the copy keeps the lock until it ends,
at its time limit at the latest (11 minutes), and so does step 6's copy,
conversion or load (about an hour). The refusal says so, and how to see what
holds the lock; the script ends nothing itself. The lock is on the root because a new host has no
backups directory yet.
On the deployment's own host, a run that still has to load the set lists the
answers the restore loses
([#4246](https://github.com/epiphany40223/parishkit/issues/4246)), a Family
DUID and a time each. It asks before the UUID is typed, so that the operator
hears of the loss, or that no list can be made and why, while stopping costs
nothing. It asks again in step 1, once no Family can submit any more, also when
the first try failed. The query has a time limit of its own, and no failure of
the list stops a restore: the end of the run says that the list is missing, or
from when on it may lack answers. The file is flushed to disk, since the load's
commit is too, and a resume after the load says that no list can be made any
more. The file is root's alone, in `/root`: outside the runtime root, which the site's
own user can write, and outside every backup. The output and the log hold its
name and its number of Families, never its lines. Each run makes a file of its
own and names the earlier ones for the same set, so a repeated run can't
replace the first list with an empty one of the restored database. A run that
refuses before step 1 deletes its own. A replacement host has no database to
ask, and a drill loses no answer, so neither makes a list. PostgreSQL is never
started for it: a run refuses without a running one anyway.
With `--replacement` it also prepares a new host and creates the roles,
refusing unless the host holds no deployment and the set's own runtime row
names the deployment. With `--drill`, used only on a disposable host that
carries the drill marker for its own name and is not the public origin's
host, it starts `web` alone with no route out, so a drill restore of a
Production set can send nothing (see the runbook's
[Scripted replacement and drill restore](../../../guides/stewardship-backup-runbook.md#scripted-replacement-and-drill-restore)).
Both refuse without `--project`, before anything is read: a new host has
nothing to check the Compose project's name against, and a site may have either
of two usual names
([#4254](https://github.com/epiphany40223/parishkit/issues/4254)).

Neither mode takes a server that has lost only its database: the first asks
that database, and `--replacement` finds the rest of the deployment. When
PostgreSQL does not run and its store holds no file, the same-host refusal
says not to start it, since that would make a new, empty database. The
operator then moves the rest aside and uses `--replacement`, as the runbook's
[The database is gone, the server is not](../../../guides/stewardship-backup-runbook.md#the-database-is-gone-the-server-is-not)
says
([#3850](https://github.com/epiphany40223/parishkit/issues/3850)). A mode of
`pk-restore` that does the moves itself was not built: it would be more code
that moves the only copies aside, for a rare case.

`pk-restore` records one exception to PS-R-003 of the
[process-safety spec](../../process-safety/spec.md#starting-programs)
(a signal is never set to "ignore";
[#2671](https://github.com/epiphany40223/parishkit/issues/2671)): the `tee`
that copies its output to the run's log starts with HUP, INT, TERM and PIPE
ignored. This is deliberate and applies to that `tee` alone. It must outlive
the signals that stop the script, so that the interrupt handler's lines and
the cleanup's report reach the log, and a closed terminal must not end it. A
handler cannot do this, because `exec tee` resets every handler. The `tee`
starts nothing, and it ends when the script's output closes: the script's
last step closes the log pipe and waits at most 5 seconds for it. Everything
else the script starts gets the default dispositions: its own guards are
no-op handlers, never "ignore".

An interrupt stops the running step with the process-tree walk that
`pk-restore` shares with `pk-admin`. Beyond PS-R-013's TERM, grace and
KILL, that walk freezes each process (STOP, then CONT) while it lists that
process's children. A step still running a tenth of a second after its
TERM is walked and sent TERM once more. The admin-automation spec's
[no-job-control rule](../admin-automation/spec.md#host-command-line)
describes both, and the risks that remain.

Both modes verify manifest/digests, application/schema compatibility, credential
availability, and the target-mode precondition before writing. They restore
database/media/config, run no forward migration (so neither takes a
half-migrated `swap_pending` set yet, #3871), and require the
restored active Stewardship YAML digest to match an applied/prepared database
configuration snapshot. A recoverable installer checkpoint is completed
idempotently; an unexplained mismatch blocks readiness and requires operator
diagnosis rather than choosing either copy. Neither `pk-restore` nor
`restore-begin` checks the parish or its ParishSoft organization. The mode
stays as restored: the restore gate, not Testing, keeps the scheduler, ordinary
worker admission, production outbox dispatch and Family mail off. Before
exposing any web route, restore invalidates
all restored administration and Family sessions and pending OAuth state
(`restore-begin` does, in the transaction that opens the review:
[issue 3727](https://github.com/epiphany40223/parishkit/issues/3727)),
and revokes every
[automation session](../admin-automation/spec.md#session-rules) (`restore`,
as `revoke-automation-sessions` does in the v1 manual restore).
A new Google sign-in is required for Admin,
Staff, and Ministry leaders; no saved cookie survives restore. The
users are restored too, so anyone removed, or given a lower role, after the backup has their old
access again until an Administrator takes it away; the runbook says when to
check. Before `web` starts, the
operator runs `pk-stewardship restore-begin --backup-at SET_NAME` in the
`admin-recovery` profile. It records a `restore_begin` runtime transition that
sets the durable `restore_review_required` gate with a new restore id and the
backup's time, and revokes every Admin session. The transition's own time ends
every earlier Family session and pending sign-in (a Family session's row is
marked ended when it is next used). It changes nothing else.
Restarting recovery keeps that
review: running `restore-begin` again with the same backup while its review
is open writes nothing and reports the open review, and the runtime
transition guard refuses a second `restore_begin` for that backup, so the
review's restore id and its held-email cutoff never move (issue 799). Such a
re-run is a success: it exits 0 and prints `restore_review_started: false`
with `restore_review_already_open: true` and the open review's restore id and
backup time; the operator continues the recovery. Performing another
restore, from a different backup, starts a new review. A restore never creates,
replaces or cancels a Family code or link: the codes and links Families were
emailed keep working once the site is released (the Administrator's hard
rule, issue 537). The
[restore release workflow](../admin-portal/spec.md#restore-release) says how a
link emailed after the backup is handled. A backup taken under a release
older than migration 0017 has no `restore-begin` and cannot use the review;
the backup runbook's limitations give the manual steps for it. A backup taken
in Testing and restored after go-live releases into Testing, and the next
go-live invites every Family again. That gate
blocks every Family authentication, access-token exchange, form, and submit
route regardless of campaign dates or Testing behavior; public requests receive
a neutral parish-branded maintenance page without Family-specific information.

Administration login and the restore-readiness workflow remain available. The
restricted maintenance pool uses existing services and their unchanged secret
mounts, not an additional privileged worker. During the gate, the owning
services claim the following dedicated queues:

| Service | Restore queue | Allowed maintenance work |
| --- | --- | --- |
| `worker` | `restore-general` | Tenant validation, read-only full refresh, provider-independent integration checks and mail rendering, hold inventory, integrity diagnostics, and non-mail operational notifications |
| `mail-dispatch` | `restore-mail` | Provider checks, Testing-recipient mail, and operational email using the normal private-key/provider boundary |
| `backup-worker` | `restore-backup` | Backup verification using only its existing backup credentials/keys |

Queues hold references to the same authoritative TaskRun/outbox records; routing
does not copy message state or grant access to another service's secrets.
Provider-dependent integration checks follow their owning service above.
Configuration/credential installers retain only their existing authorized
target-specific workflow queues. The scheduler may recover admissible
maintenance hints but may not materialize live campaign schedules. Services
must not claim ordinary restored work, dispatch `production` outbox rows,
write to ParishSoft, or generate ordinary campaign exports while gated. Every
maintenance task carries a type checked at creation, claim, and external-effect
boundaries; a queue name alone never authorizes work. On release the existing
services resume their ordinary queue admission under the same credential mounts.

The gate can be cleared only by a signed-in Administrator through the
[restore release workflow](../admin-portal/spec.md#restore-release), as a
`restore_release` runtime transition, refused while any email still needs a
hold. Clearing the gate is one audited transaction; mode and the current
campaign stay as restored. Failed or abandoned review leaves the restore gate,
Family access, and live delivery disabled while restricted maintenance work
remains available.

Restore review holds every Production invitation and reminder that was due at
the restore and may have gone out after the backup, as durable
`RestoreDeliveryHold` rows whose window runs from the backup's time to the
restore. The
[restore release workflow](../admin-portal/spec.md#restore-release) says
exactly which emails are held, among them a reminder skipped before the backup
because its Family could not be emailed, which may have been made again since.
The invitation is held for every Family in the campaign, whatever its restored
eligibility, so a Family that became eligible after the backup is not invited
twice. A Family first added to ParishSoft after
the backup is not in the restored data; if it was invited before the restore,
a refresh after release invites it again. Holds never apply to operational
notifications. An undecided hold keeps its own email back for good. An
undecided invitation also keeps back every reminder of that Family, so the
release preview counts those Families. A hold left undecided can still be
decided after release, as the
[restore release workflow](../admin-portal/spec.md#restore-release) says.
The Admin can resolve each hold as assumed delivered or authorize resend after
acknowledging duplicate risk; neither the restore command nor the release may
globally treat unknown delivery as provider success.

Quarterly restore drills restore to an isolated environment, run integrity and
application checks, and record success/failure metadata. The target recovery
point objective is 24 hours; recovery time is documented/measured rather than
promised as HA. Between drills, CI rehearses a restore whenever its
operational job runs (a manual dispatch, or a non-draft pull request whose
changed paths can affect the operational scenarios): a backup taken by the
backup profile of the image CI builds from the release image's Dockerfile is
opened, checked and compared by that image's own tools and restored into a
fresh PostgreSQL, as the backup runbook's
[restore drill](../../../guides/stewardship-backup-runbook.md#restore-drill)
describes ([#305](https://github.com/epiphany40223/parishkit/issues/305)).

The first drill on a real Production set ran on 2026-11-02
([#2329](https://github.com/epiphany40223/parishkit/issues/2329)): `pk-restore
--drill` from `stewardship-v1.27.0` restored a set from before the uploader
login (about 5 minutes) and a v1.27.0 set (about 5 minutes), and recovered a
lost uploader password file (1 minute 9 seconds), all with the checks the
runbook lists passing. The runbook's
[Drill record](../../../guides/stewardship-backup-runbook.md#drill-record)
holds the details and what the drill changed in the procedure; a
replacement or drill host then needed a registry login for `pk-restore`'s
image pull, which the package's change to public on 2026-11-29 removed.

## Temporary retention and housekeeping

Generated export files are point-in-time: they are kept only for a short
download window, as [point-in-time exports](#point-in-time-exports) below
defines.

The example Families that a refused large ParishSoft change records (DUID
and directory name only, in `stewardship_source_drop_example`) are deleted
under the rules of
[accept a large ParishSoft change once](../admin-portal/spec.md#accept-a-large-parishsoft-change-once)
(ADM-13): when the refusal is superseded, promoted over or accepted, and at
most seven days after the refusal by default. The worker's hourly
housekeeping deletes them, and no reader shows one whose deletion is due.
After a restore by hand, step 6 of the backup runbook deletes them at once.
`pk-restore` does too, in its step 7, where it also expires the set's
unfinished backup requests; if that fails it says so, goes on, and leaves
both to the housekeeping
([#3728](https://github.com/epiphany40223/parishkit/issues/3728)). The worker's
hourly housekeeping, the
[maintenance task](../admin-automation/spec.md#maintenance-task), removes the
[service status record](../admin-portal/spec.md#service-status-records) of
a process that has not reported for a day.

Slot decision records, both `skipped` and `held` (see
[skipped around Family emails](../background-processing/spec.md#skipped-around-family-emails)),
are deleted eight days after their due time, by the same idempotent
housekeeping; nothing reads them further back.

ParishSoft answers are never cached on disk, and tasks store no broker
results. Upload staging, failed wizard staging and ended sessions have
cleanup jobs; Docker rotates the container logs (five files of 10 MB for
each container).

Cleanup is idempotent, scoped to explicit subdirectories/records, and cannot
follow unsafe symlinks or broad/unresolved paths. Generic operational-cache
cleanup never deletes source snapshots, submissions, audit history, or backups.
Only the dedicated source-compaction service may thin unprotected snapshot
corpora, under the normative retention and reference guards in the
[data specification](../data/spec.md#source-snapshot).

Each refresh runs this retention first (`source/compaction.py`), under the
source lease's `compaction` phase and outside the work-order lock, within a
60-second time budget. It removes nothing while a restore review is open,
and a failure in it is logged but never fails the refresh:

- report fact cleanup (the derived-fact compaction below) goes first and has
  at most half of it;
- report fact cleanup waits no more than about a second for a row lock;
- each reclaim statement has its own time limit;
- the compaction lease is released even while the worker stops gracefully.

A stop at any of these limits is recorded in the timeout log, and the next
refresh resumes the work. Stops that keep happening without progress open
the [retention incident](../admin-portal/spec.md#parishsoft-refresh-panel)
([#833](https://github.com/epiphany40223/parishkit/issues/833)).

Derived-fact compaction runs as that first share of each refresh's
retention, in bounded batches (one generation per short transaction), under
the [derived fact retention policy](../data/spec.md#derived-fact-retention);
it has no schedule or interval of its own, so it runs as often as refreshes
do. It removes only eligible superseded generations, respects campaign purge/
restore gates, and resumes safely after interruption. Record counts, duration,
last successful completion, and eligible backlog without copying report values;
surface failures through normal task monitoring. Do not put fact deletion in
unrestricted generic cache cleanup. This is an explicit exception for disposable
derived calculations, not a change to source/submission or pinned-report
retention.

Live campaign data otherwise remains for the installation's life. There is no
campaign purge: an installation runs one campaign and is taken down after its
archive workbook is downloaded
([One campaign per installation](../spec.md#one-campaign-per-installation)).

### Point-in-time exports

An export is a point-in-time function: it is prepared, offered for download
for a short time, then gone. The parish keeps no copy of earlier exports, and
neither the Admin portal nor the command line keeps a history of them; a
person who wants to keep a file keeps the copy they downloaded (the
Administrator, 2026-10-15,
[#1398](https://github.com/epiphany40223/parishkit/issues/1398)). This is the
normative rule for every export in the shared lifecycle of the
[export worker](../background-processing/spec.md#exports-and-graph-rendering),
including Past campaigns'
[Download campaign archive](../campaign-history/spec.md#download-campaign-archive)
and the command line's `export` commands; other specs link here rather than
restating it. Downloads that stream their file in the response store no copy
and are point-in-time already.

- **Download window.** A finished file can be downloaded, as often as
  needed, for one window after it is ready: the window starts when its
  publication is created and lasts 1 hour by default. A new publication
  records that end as its `expires_at`. The window ends at the earlier of
  `expires_at` and the publication's creation time plus the current
  setting, so a shorter setting applies at once to files already published,
  and a longer one never extends them. Each download still uses its own
  short-lived, single-use grant. Repeat downloads within the window cover a
  transfer the browser did not finish, since a grant used up on the server
  is no proof that the file arrived.
- **The window setting.** Deployment YAML sets the window in whole minutes
  (`export_download_window_minutes`, default 60). Startup validation refuses
  a value below 15 or above 240, since the plaintext exception below relies
  on the window staying short.
- **When an export ends,** the worker's export cleanup deletes its file, if
  it has one, and the scheduler, within a minute, its saved data: the
  capture of what the request read
  (which can hold private contact or giving detail) is discarded, its
  fact-generation and source-snapshot pins are released, and the request no
  longer names the fact generation it read, so that generation can be
  compacted. An export ends at the first of:
  - its download window ending, for a published file;
  - its cancellation, for a cancelled request (its saved data goes once its
    work has stopped, so a render at its safe point never loses its capture);
  - its latest failed attempt's time plus the current setting, for a failed
    request that has not been retried by then. Retry is offered only until then, so a
    failed request that can still be retried keeps its saved data, and one
    that can no longer be retried keeps nothing.

  Nothing can rebuild a file afterwards, so there is no Regenerate: a person
  who needs the file again exports it again from its report, which reads the
  data as it is then. A failed cleanup is retried as
  [export cleanup recovery](../background-processing/spec.md#export-cleanup-recovery)
  says.
- **What stays.** The request and its attempt, publication, grant, download,
  cancellation and cleanup records stay, without the saved data, as
  operational and audit history. Every audit event whose subject is an
  export request carries the context keys `report` (the request's report
  kind, as an export's state document prints it; the removed latest-data
  export's events say `participation`) and `format` (`csv`, `xlsx`, `pdf` or `png`):
  `export_requested`, `export_cancelled`, `export_downloaded`,
  `campaign_comparison_exported`, `campaign_archive_exported` and each
  `admin_cmd_export_*` event. So for events recorded under this rule, "who
  exported what, and when" needs no export row. Events recorded before it
  lack those keys and still rely on the request rows, which is one reason
  the rows stay.
- **No history.** No page or command lists earlier exports, and an export's
  status page is only its preparing step; what that page shows, during and
  after the window, is the portal-wide
  [point-in-time downloads](../ui-conventions/spec.md#point-in-time-downloads)
  rule.
- **Exports made before this rule** follow it too. Their window ends by the
  same rule, which counts from when the publication was created, so the
  seven-day `expires_at` their immutable publications recorded no longer
  keeps them; an older cancelled or failed request ends by the rules
  above. The forward migration that brings the rule in, under the
  [post-launch schema policy](#post-launch-schema-policy), makes cleanup use
  that end. At deploy, cleanup then deletes the saved data and releases the
  pins of every export that has already ended, including those whose file
  expired earlier and whose capture was kept only for Regenerate. No applied
  migration is edited, and no table, row of history or database is dropped.

Exports, including Family-code and mail-merge exports, are intentionally
stored without application-layer encryption during their download window.
Plaintext exposure to the owning application account and privileged host
operators is an accepted product risk; the low-sensitivity classification of
campaign codes does not make the accompanying parishioner information public.
Owner-only storage under [runtime storage](#runtime-storage), authenticated
downloads, and the short window are the selected controls. Export encryption
or a shorter code-specific window is not required. This exception does not
change encrypted backup or database-field encryption requirements.

## Observability and health

Containers log structured JSON to stdout/stderr with correlation IDs and safe
context. A failure line may also carry `error_class`, the `module.qualname` of
the exception's type (for example `builtins.AttributeError`): a name the code
controls, never the exception's text, accepted only beside a `failure_kind`
and only as a bounded dotted identifier; a name that is not one is left
out, and the line is still logged. Only a caller whose failure has no
other trace adds it, such as the
[admin command line](../admin-automation/spec.md#correlation-and-logging).
Application operational/audit storage is separately queryable in the
Admin UI. Metrics include request latency/error, sessions, queue depth/age,
task duration/failure, scheduler lag, outbox age/delivery, ParishSoft snapshot
age, database/broker health, disk usage, backup age, and TLS expiry. In v1
`/metrics` (`runtime_health.py`) exposes only readiness per dependency, free
bytes in the reports and media stores, the database's connection count, and
HTTP responses by status class with a request-duration histogram
(the
[speed of the Family form](#counters-for-the-speed-of-the-family-form)
is counted beside them, for System health alone, which also shows the
[free disk space](#free-disk-space)); the rest are deferred with the
[Phase 7 hardening cuts](../../../plans/stewardship/v1-launch.md#reduced-for-v1),
and Administrators see backup age, ParishSoft data age and the mail
sender's state on [System health](../admin-portal/spec.md#system-health)
instead.

Stewardship's services meet the ParishKit-wide timeout rule,
[PS-R-014](../../process-safety/spec.md#limits-stopping-and-reaping),
this way. Every time limit that stops work leaves an operational log entry,
using the `timeout` context (task id, type and attempt when known, limit and elapsed
seconds, a reviewed name for the limit, and an occurrence count when one
entry summarizes several). A read deadline, a PostgreSQL
statement, lock or transaction timeout (including the lease renewal's own
lock and statement limits and its drain limit), or a helper process killed at its
deadline is an ERROR (`task_timed_out`, `helper_timed_out`). One exception
is a lease renewal's lock or statement timeout that is retried while the
lease keeps its margin: a WARNING with outcome `retry`; the timeout that
ends the run is the ERROR, with outcome `failed`. Those WARNINGs are the
rollout measure for the retry: their count per day (System logs, level
WARNING, event `task_timed_out`) says how often renewals queue behind the
work-order lock, and any ERROR among them says a run was lost to it. A
ParishSoft load stopped at its own time bound is a WARNING too
(`source_load_budget`), since the refresh retries it as a
[slow provider](../background-processing/spec.md#full-cycle). A helper entry is
written right after the kill and names the helper (a mail, ParishSoft or provider
check helper) and the task it served, when a worker runs it. The go-live
public web address check's DNS helper, killed at five seconds, is
`origin_check` with the helper `origin_check_worker`
([#2671](https://github.com/epiphany40223/parishkit/issues/2671)). A web worker
killed by Gunicorn's master is a `helper_timed_out` ERROR as well, which the
master writes just before the kill on the web login's own connection, without
loading Django. It is `web_drain` when a worker is still serving at the end of
a stop's grace, with how many workers were killed. That grace is the
container's stop grace less a margin, so the kill and its entry come before
Docker's, as for the
[worker's sibling processes](../background-processing/spec.md#worker-queues-and-processes). It is
`web_heartbeat` when a worker was silent for longer than the server timeout.
The master waits at most five seconds for the entry before it kills. A lost worker
lease is a WARNING, and an ERROR with the failed outcome when it ends the
task's last attempt (`task_lease_lost`). Housekeeping that stops at its time
budget and resumes on its next run is INFO for retention and WARNING for the
off-site backup copy (`work_budget_reached`). Entries that precede a process
exit or a rolled-back transaction are written on their own short-lived
database connection; recording never raises, so a failure to record cannot
replace the original outcome. The same facts (the limit's name, the limit
and the elapsed seconds) go to the process log first, before the durable
write. Each process writes one durable entry at a time, so a consumer
process holds at most its task, lease-renewal and one timeout-log
connection; an entry that waits more than five seconds for its turn is not
written durably, and only the process log records it, with that first
line and a WARNING `task_timed_out` for `timeout_log_slot` giving that
limit and the wait (see the
[Family mail dispatch guide](../../../guides/stewardship-family-mail-dispatch.md#two-mail-consumers)).
A [service status record](../admin-portal/spec.md#service-status-records)
write stopped by its own statement or lock limit is a WARNING
`task_timed_out` that names no task, even when the write ran on a task's
thread, because no task was stopped. Each one is recorded; a process tries
the write at most once a minute, which spaces them. A Family's request that
stops waiting for the work-order lock
([#3753](https://github.com/epiphany40223/parishkit/issues/3753)) is a WARNING
too, which opens no incident. Each has its process-log line
(`family_form_lock` or `family_submit_lock`, the limit and the wait), and each
web process writes at most one durable `lock_timeout` entry a minute, with the
count since its last one. Waits ended after an entry are counted in the next,
if there is one; the process log has each. Neither names a Family. There are six
exceptions to the durable entry, which go to the process log only:

- an online service's `startup_database_wait` timeout, because the database
  is what is unavailable (see [online service startup](#online-service-startup));
- a configuration or credential installer's service status write timeout,
  because the installers' logins have no operational-log grant, and their
  records are for display only, so they do not justify giving them one;
- a refused Admin input's durable write stopped by its own limits
  (`refusal_log_write`), because a second durable write would most likely
  meet the same limit and delay the refused answer again (see
  [Admin input refusals](#admin-input-refusals));
- a failed Family submit's durable write (`submit_log_write`), for the same
  reason (see
  [a Family's submit that failed](../background-processing/spec.md#a-familys-submit-that-failed));
- the limits of [`/status`](#status-for-an-outside-monitor)'s own read,
  because the database is what does not answer. The line that names the
  database, or the mail outage that could not be read, gives the limit and the
  elapsed seconds, once until the read works again;
- the limit of the one-off that tells of a failed update (`update_notice`),
  because the site is down and the updater keeps that command's own log (see
  [`notify`](../../host-tooling/spec.md#stewardship)).

Process safety follows ParishKit's
[process-safety rules](../../process-safety/spec.md) (the `PS-R-…` IDs are
theirs), with three recorded exceptions
([#2671](https://github.com/epiphany40223/parishkit/issues/2671)):

- **Short-lived helpers are killed at once.** The helper processes
  (provider checks, Family and readiness mail delivery, the ParishSoft
  transport, the chart renderer, the archive workbook check and the go-live
  public web address check's DNS lookup) are each
  one isolated Python process that starts no children. At its deadline the
  caller sends KILL with no TERM or grace (PS-R-013), reaps the helper
  within five seconds through its still-unreaped `Popen` handle, and writes
  the `helper_timed_out` entry above. A helper that cannot be reaped then
  is a drain failure, and is not signalled again. The caller has already settled
  the exchange as timed out at the deadline (a mail helper's caller only then
  reads whether
  [the email may have been sent](../background-processing/spec.md#sending-through-the-workspace-smtp-relay)),
  and the helper has nothing to clean up, so a grace would only hold the
  caller longer. Most helpers run in their caller's process group (PS-R-004); since each starts no
  children, the kill still stops all of it. The ParishSoft transport's
  helper leads a group of its own, so a terminal's Ctrl-C or hangup
  reaches only its caller: the human-run contact smoke check holds HUP,
  INT and TERM until its restore ends, then exits with 128 plus the
  signal's number (PS-R-016). A caller killed outright does not take that
  helper with it; the helper's parent watch ends it within about half a
  second.
- **A sibling consumer's drain is a TERM to it alone.** The worker's and
  mail dispatch's second consumer process leads a process group of its
  own, but the forwarded stop request is a TERM to the sibling only: it
  stops its own helpers as it drains, and a TERM to them would cut off a
  send in progress. Past the grace less the kill margin, the KILL goes to
  the sibling's group while the sibling is still unreaped, just after its
  `helper_timed_out` entry, and the sibling is then reaped within five
  seconds; one still there is reported and left unreaped (PS-R-015). The
  KILL reaches the helpers that run in the sibling's group, but not the
  ParishSoft transport's helper, which leads a group of its own: that
  helper exits through its parent watch within about half a second of the
  sibling's death.
- **The restore commands stop one process at a time.** `restore-check`
  and `restore-compare` run `pg_restore` and `pg_dump` in their own
  process group, not a group of each child's own (PS-R-004), and stop
  each child by its still-unreaped `Popen` handle rather than its group
  (PS-R-013). Each child is one program that starts no children here (no
  `--jobs`), so the process is all there is to stop, and the handle sends
  nothing once the child is reaped (PS-R-009). These commands run in the
  foreground of an operator's session, where a terminal's Ctrl-C reaching
  the children as well as the command is wanted: the command then stops
  them the same way. The backup's `pg_dump` (custom format, no `--jobs`)
  is stopped by its handle in the same way, for the same reason.

`restore-check` and `restore-compare` stop `pg_restore` and `pg_dump` at
their limits with TERM, a ten-second grace and then KILL, holding a
further Ctrl-C until the stop and its record are done. They never use
the deployment's database, so their timeout line on standard error is the
record: `pk-restore` keeps it in its run log, and the backup runbook keeps
it as `compare-log.jsonl`.

The backup stops `pg_dump` at two hours (`backup.DUMP_SECONDS`, less the
[waits and passes](#backup) before this dump) the same
way: TERM, the ten-second grace, KILL and a reap of at most five seconds.
`pg_dump`'s standard input is `/dev/null`. The stop is recorded as a
`task_timed_out` WARNING naming `backup_dump`, the limit and the elapsed
time, followed by the `backup_dump_failed` refusal. The record goes to the
process log and, as a durable entry System logs shows, to the operational
log, written under the backup login, which may append timeout entries
(frozen migration 0221 admits `backup_dump` in the timeout context;
[#2889](https://github.com/epiphany40223/parishkit/issues/2889)). The
durable write is best effort, like every timeout entry: on a database
without 0221 (a scheduled backup while a users swap is pending, or a
pre-upgrade backup before `migrate`) or one that cannot be reached, the
process log says the write failed, and the refusal and the non-zero exit
follow unchanged.
Anything that limits a whole backup run, such as the scripted upgrade's
pre-upgrade backup, must allow more than
`backup.BACKUP_RUN_MIN_OUTER_SECONDS`, so the backup's own stop and its
line come first. That floor is the scheduled lock wait
(`SCHEDULED_LOCK_SECONDS`, 1800 s), plus `DUMP_SECONDS`, the grace and the
reap, plus two `STREAM_WAIT_SECONDS` thread joins of 30 s each. The
files step and the manifest come on top and have no limit of their own, so
the caller adds a margin for them.

*Decided exception (2026-12-19, on #3216; written in
[#3468](https://github.com/epiphany40223/parishkit/issues/3468)):* under
the updater the pre-upgrade backup shares 45 minutes with its off-site
copy (HT-R-047), less than that floor. The worker and mail-dispatch are
stopped meanwhile and the update window is three hours, so a backup this
slow is better given up, and tried again in the next window, than waited
for. The backup's own stop and its System logs entry then do not come
first, a departure from PS-R-013. The host half kills the backup, removes
its container, records what, the limit and the elapsed time in its
transcript under `/var/log` (PS-R-014), and starts the services again with
`web` still serving.

Each runtime login may write only the operational log entries its own code
writes (#389). The table's writer trigger holds a closed list of (schema,
event, level) per login: every login may record the four timeout events at
INFO, WARNING or ERROR; web adds only an unusable source Member, a Family
engagement failure, a failed
[Admin command-line command](../admin-automation/spec.md#correlation-and-logging)
(#617) and a refused Admin input (`admin_input_refused`, schema
`refusal`, at INFO or WARNING; see
[Admin input refusals](#admin-input-refusals)), and one CRITICAL entry, a
[Family's submit that failed](../background-processing/spec.md#a-familys-submit-that-failed)
(`family_submit_failed`, schema `family_submit`);
the worker and scheduler add the entries of their own failure, health and
lag paths; mail dispatch and the backup add one CRITICAL entry each
(`retry_refusal_unrecorded` and `backup_key_unusable`). No direct entry may name an actor, except a refused Admin
input, which must name the user it refused: the trigger refuses those two
web tuples with no actor, so the database itself keeps anonymous refusals
out. That exception holds for those two tuples only, and moves no trust
boundary, because the web login already names an actor on every audit
record it writes. Each entry gets the
database's own time. Entries written inside
SECURITY DEFINER functions run as the schema owner and are not limited by it.
A new write path therefore needs a forward migration that extends the list.

The pre-flight tool, `tools/stewardship-preflight.py`, is a recorded
exception to the process-safety rule that every timeout leaves a persistent
record (PS-R-014 in ParishKit's
[process-safety rules](../../process-safety/spec.md#limits-stopping-and-reaping)).
It is a
developer tool that a person runs at a terminal, not part of a deployment,
and it keeps no log file: its record of a stopped call (what, the limit
and the elapsed time) is its terminal output only, as its
[guide](../../../guides/stewardship-browser-ci.md#local-linux-firefox-and-webkit-runs-1156)
describes. Decided on 2026-12-05
([#2671](https://github.com/epiphany40223/parishkit/issues/2671)). The
frozen-migration number check, `tools/stewardship-migration-numbers.py`
(see the [post-launch schema policy](#post-launch-schema-policy)), runs
its git and gh calls through the pre-flight tool's runner and is the same
kind of terminal tool; extending this exception to it awaits the
Administrator's decision
([#2791](https://github.com/epiphany40223/parishkit/issues/2791)).

`/health/live` confirms the web process loop only. `/health/ready` confirms the
database, migrations, Valkey limiter store, and configuration needed for the
deployment's current setup phase; it must not call external services per probe.
A bootstrapped but product-unconfigured deployment is ready when it can safely
serve login and the first-Admin wizard, even though campaign/integration
readiness is incomplete. After the wizard commits the configured marker,
readiness additionally requires the critical credential references and durable
configuration for normal operation. Worker/scheduler health uses heartbeats and
queue-lag records.

Container health checks use `/health/live`, not `/health/ready`. A failing
check marks the container unhealthy but restarts nothing; Docker restarts a
container only when its process exits. A web server that stays unhealthy
raises the CRITICAL web alert instead
([unresponsive web server](../background-processing/spec.md#unresponsive-web-server)).
Readiness is an operator and alerting signal only; no proxy or orchestrator
removes this single application instance from traffic when it fails. Admission
middleware independently fails closed for guessable-credential authentication
when Valkey is unavailable, without restarting an otherwise live web process or
keeping one from starting; existing authenticated sessions and opaque-token
exchange can remain available as specified by the architecture. An upgrade
still fails then: its last check, `pk-stewardship health`, asks Valkey itself,
and also reports Valkey as failing while the web's own record of the limiter
outage is open, as when Valkey answers but refuses what the limiter's check
reads. Each start of the web, and its periodic check, closes that record once
that check passes, so a record from an earlier process or a restored set does not count
against a sound site. `/health/ready` and `/status` do not read it.

The two HTTP health routes are internal-only and return no phase or reason
detail. `pk-stewardship health` provides detailed operator diagnostics on the VM
without creating a public endpoint. `pk-stewardship source-form-check` is a
read-only web-container diagnostic that lists, by Family DUID, Member DUID and
field name only, each ParishSoft Member or contact value or record that would
refuse a current Family's form; the [deployment
runbook](../../../guides/stewardship-deployment-runbook.md#staff-validation-checklist)
says when to run it. Administrators see the same list, from the same check, on
the [Families the form cannot open](../admin-portal/spec.md#system-health-page)
page linked from System health. `pk-stewardship engagement-backfill` is admitted
the same way and fills the [Family engagement
record](../data/spec.md#family-engagement) once after the release that
introduces it.

Administrators see this health in plain words, and fix its routine
problems, on the Admin portal's
[System health](../admin-portal/spec.md#system-health) page (ADM-13). The
page works through durable requests that the services act on, so the web
process gains no Docker access, backup credential or host command.

The application exposes Prometheus-compatible metrics only at `/metrics` on its
internal Compose interface. The route requires an `Authorization: Bearer`
credential, compares it in constant time, and returns the ordinary not-found
response when authentication fails. Bootstrap generates the random credential
as an owner-only file; Compose mounts that individual file read-only only into
`web` and an explicitly authorized metrics client. Its credential installer
can replace it, and `web` must then acknowledge the new safe fingerprint
before the old value is retired (`web` is the only consumer asked; a metrics
client is not), but no page or command requests that yet, so the installer
is [not started](#runtime-storage).
Neither the credential nor its hash appears in URLs, logs, metrics, support
bundles, or the database.

No health or metrics endpoint exposes parish names, Family/Member data, emails,
tokens, campaign content, or credentials. Caddy never proxies any of these three
internal paths, even when a caller supplies a valid metrics credential.

### Counters for the speed of the Family form

System health says how long the Family form takes
([#3802](https://github.com/epiphany40223/parishkit/issues/3802),
`runtime_health.py`). The counters behind `/metrics` cover all pages since the
broker's data began, so they can't say whether the Family form is slow now.
The one Valkey call that adds a finished request to them therefore also adds
it, when it opened the form or submitted it, to that step's figures for the
current five minutes: how many, their total time, and how many were slow. It
adds no call to a request. The answer is made before the call, which has a
50 ms limit for each step and whose failure is ignored.

- A slot's key is `stewardship:ops:v1:family:<limit>:<slot>`, under the prefix
  the web login already has, and ends an hour after its last use. It holds the
  step's name and three totals, never a Family, address or link.
- The limit in seconds is part of the key, so while an update that changes it
  runs, the old and the new web processes count apart.
- The limit, the least number of requests and the share that is too much are
  three constants (`FAMILY_SLOW_SECONDS`, `FAMILY_SLOW_REQUESTS` and
  `FAMILY_SLOW_PERCENT`). The portal's
  [table and warning](../admin-portal/spec.md#speed-of-the-family-form) use
  them. `/metrics` does not show these figures.

### Free disk space

System health and Home show the server's free disk space and warn before it
runs out ([#3768](https://github.com/epiphany40223/parishkit/issues/3768),
`disk_space.py`). Web measures it, through the `reports` and `media` folders it
already mounts, so it needs no other mount or right.

**Whose disk it is.** By default the database, the uploaded files, the backups
and the reports are all under the site's root, so what web reads is the
database's disk too. Web cannot prove that, and these stay unseen:

- **The database's or the backups' path is set elsewhere:** neither in the
  site's persistent folder together with the uploaded files, nor under the
  site's root with one of the two folders. Two folders side by side anywhere
  else, such as in `/mnt`, may be two disks, so they count as elsewhere. Web
  reads that from its settings, and System health says so.
- **A separate disk is mounted at the database's or the backups' own folder.**
  Nothing tells web.
- **Docker's images are on another disk.**
- **A disk that fills within minutes, has no inodes left, or is failing.**
- **A database that a full disk already stopped:** System health cannot open,
  and only `/status` tells.

If the two folders are on different disks, the one with less free space counts.

**The limits.** "Free" is what an ordinary program may use, without root's
reserve. A GB here is 2^30 bytes, as in the size of a backup.

| State | Free space is below | On an 80 GB disk |
| --- | --- | --- |
| Low, a warning | the largest of 10 GB, 15% of the disk (at most 15 GB), and 5 GB plus twice the last backup | 12 GB |
| Nearly full, an error | 5% of the disk, but at least 2 GB and at most 5 GB | 4 GB |

A share alone is too little on a small disk, and warns too early on a large
one. The third part is about what the updater asks for, new images and two
backups, so the warning is meant to come before it refuses an update. That is
an estimate, not measured: the updater works from the size of the running
image. The release images together take about 3.5 GB.

The share stops at 15 GB because the installer accepts a disk with 20 GB free.
After the images about 16 GB of that is left, so a new site does not start with
the warning.

**Reading it** asks the filesystem for its size, in a thread of its own. Each
web process keeps a reading for ten seconds, a failed one too, so the processes
agree within about that time. A page waits at most a second for a new one, and
after that second no page waits for a disk that hangs. While a new reading is
slow, the last one still serves until it is a minute old, so a slow disk does
not take a warning away. A figure that could not be read is said to be so, and
is neither a warning nor an error of the page. A size of nothing, or a free
space below nothing or above the size, counts as not read. Near a limit the
warning can come and go; the alert below and `/status` do not.

Each web process logs one `request_completed` WARNING with the `failure_kind`
`disk_space_unread` when its pages can no longer say the figures, and one INFO,
`disk_space_read_again`, when they can. The first names the error's type, or
none when the reading took too long, and never a path. A low disk logs nothing.

**The alert.** Administrators get one [alert](../background-processing/spec.md#critical-errors-and-notification),
by email and, where set up, in Slack, when the disk is low, and one when that
is over (`jobs/disk_health.py`, the incident kind `disk_low`). The general
worker mounts the same two folders, so operational intake reads the disk there
once a minute, whether or not anybody looks at a page, and judges it by the
limits above.

- **Low** alerts once it has lasted an hour, since an update or a backup needs
  room for a while. Until then it is a silent WARNING episode, and ends as
  silently. **Nearly full** alerts at once.
- **While it lasts** the alert is repeated once a day, whatever the operational
  policy's minutes, and says the same for both states. A disk that goes from
  low to nearly full after the alert therefore sends no other before the next
  day's; System health shows it at once.
- **It ends** once the disk has 2 GB more than the limit, or has stayed above
  the limit for a day. Between the two it is neither repeated nor ended, so
  space that moves about the limit sends no string of alerts.
- **A disk that could not be read** opens, repeats and ends nothing. The worker
  logs that as web does.
- **It holds up nothing else.** Intake reads before it takes the work order,
  and waits a second at most, so no email and no Submit waits for a disk that
  hangs.
- **It says** "The server disk is filling up", what may fail, to ask the server
  operator, and where System health shows the figure. The words are fixed, as
  every alert's are, so they give no figure.

The alert sees no more than System health does (above), and a disk so full that
the database stops sends none. While no source scope is admitted, as before
setup or during a restore review, a disk that becomes low may wait until that
ends, since nothing else need wake intake. So the server operator still watches
the disk with the server's own monitoring.

**An outside monitor** hears of a nearly full disk, never of a low one: see
[the disk](#status-for-an-outside-monitor) in the next section.

### Status for an outside monitor

A site cannot report its own end: the scheduler queues each alert, the worker
makes it and the database holds it
([#3764](https://github.com/epiphany40223/parishkit/issues/3764)). So an
ordinary outside monitoring service asks one public address, `/status`. It
answers 200 and `ok` while the site can do its work, and 503 and `not ok`
while it cannot, or may soon stop because the disk is nearly full. No vendor
is needed or assumed. The
[launch runbooks](../../../guides/stewardship-launch-runbooks.md#outside-monitor)
say what to enter in one, and what to do when it reports a failure.

**What it judges** (`outside_status.py`): that the database answers, that
Valkey answers, that the worker, the scheduler and mail dispatch, each
with every process it runs, are not "not running" or "not reported" by
System health's own rules and limit
([service status records](../admin-portal/spec.md#service-status-records)),
that no running mail sender is halted while Families' emails are due, that no
mail outage has kept those emails from going out for an hour, and that the disk
is not nearly full.
System health and this answer share one function for the services
(`system_health._processes`), and one reading of the disk. It uses the web
login's existing rights and needs no session. It only reads, but for one
Valkey key for a nearly full disk (below).

| State | Answer | How fast |
| --- | --- | --- |
| The scheduler, worker or mail sender stopped, or hangs and no longer reports | not ok | within about 3½ minutes of its last report |
| One of them keeps restarting | not ok, until its last start is three minutes old | after its fourth start in ten minutes |
| The scheduler runs, but its every pass fails: a step raises, or Valkey takes none of the hints that are due | not ok | about 6 to 7 minutes after it began |
| A mail sender is halted in Production, with a campaign that is scheduled or open | not ok | within about 1½ minutes; ok again within a minute of **Clear the halt** |
| A mail outage has lasted an hour in Production, with a campaign that is scheduled or open | not ok | within about 20 seconds; ok again as soon after an email has gone out |
| The database refuses, or is gone | not ok | within about 20 seconds |
| The database is too slow: the read passes its limit of 2 seconds, or 1 for a lock | not ok | within about 20 seconds |
| The check takes more than 3 seconds, or hangs | not ok | once the last answer is a minute old; so at once for a monitor that asks once a minute or less often |
| Valkey is down while web runs or starts: new sign-ins with a code are refused, and background work does not start | not ok | within about 25 seconds |
| Web is stopped | 503, Caddy's maintenance page | within about 5 seconds |
| Web hangs, or the server, its network or its certificate fails | none; the monitor's own time limit | at once |
| The worker, scheduler or mail sender restarts | ok, since the record it left is still current when the new one is written | |
| The whole server starts | not ok until each service has reported, usually seconds after web answers | |
| An update, or maintenance by the operator | see below | |
| PostgreSQL, Valkey or web restarts | not ok, or no answer, if it is asked meanwhile | until it answers again |
| A person paused the mail, or a mail sender is held at a limit or waiting out an outage of less than an hour | ok | |
| A mail sender is halted or waits out an outage of any length in Testing, or with no campaign scheduled or open | ok | |
| Mail dispatch is set to one sender | ok, but for a minute or two at the change | |
| Before setup, or an integration is not set up | ok: the services run and report all the same | |
| Testing mode | as in Production, but for a halt and a mail outage | |
| Restore review | ok once the background services are started; the answer says nothing of the review | |
| The Family portal is closed for maintenance | ok: an Administrator chose it | |
| The disk is nearly full: less than 5% free, but at least 2 GB and at most 5 GB | not ok, until it has 2 GB more than the limit, or for ten minutes after it was last below it | within about 30 seconds |
| The disk is low, or could not be read | ok | |

- **A halted mail sender** ends its halt only when a person acts, and the
  alert emails of the site usually fail for the same cause (not when the
  [emails themselves are refused](../background-processing/spec.md#when-the-provider-keeps-refusing-the-emails)).
  It counts only in
  Production with a campaign that is scheduled or open (the campaign's state,
  paused or not), when Families' emails are due: a bad key or relay rule
  during a test, or between campaigns, would otherwise alarm day and night,
  and its monitor be ignored. A site without its mail key has no halt. The
  record holds only the Family sender's state, so a fault met only by alerts,
  security notices and leaders' mail is not seen here.
- **A mail outage that lasts**
  ([#4280](https://github.com/epiphany40223/parishkit/issues/4280)) ends by
  itself once its cause is gone, but a person may have to correct that, and the
  alert's own email takes the way that fails. After an hour it counts, under
  the same condition as a halt. A shorter one stays `ok`, since a monitor that
  alarms often is ignored.
  - **Its start** is the first of the stored tries that could not reach the
    mail service (`smtp_unavailable`), of the current campaign's Production
    emails that are still unsent, with no email of any kind accepted since. So
    a restart of the mail sender or the server doesn't begin the hour anew, one
    working sender of the two is enough for `ok`, and a refused key or a site
    without its mail key is no outage. Neither is a sending limit: while a mail
    sender is held at Gmail's, Google has answered since.
  - **The tries are of at least two emails.** A single waiting email never
    counts, however long it fails: with nothing else due it may be the email
    itself. In a send, each try takes another email, the one that has waited
    longest, and two senders never try the same one at once.
  - **Its tries** are at most half an hour apart; a paused sender makes one
    about every ten minutes. After a longer silence, as when the server was off
    or nothing was due, the next failed try begins a new outage. So an old
    outage never counts, and one during which a person pauses the mail ends
    here within half an hour.
  - **Once every email of it was sent or cancelled**, it is over at once.
  - **Two other stored facts are not used.** The mail sender's own state begins
    anew at each try and restart, and stays "paused" with nothing due. The
    incident "Email sending failed" may be open for another cause.
  - **Not seen here:** an outage met only by alerts, security notices and
    leaders' mail, one with a single email due, and a connection that always breaks after the email's text
    was sent, whose emails become "Not sure it arrived" and wait for a person.
  - **If this read fails** or passes its limit, it counts as no outage, and
    the other parts still answer. Web's process log has one WARNING,
    `outside_status_mail_outage_unread`, until the read works again.
- **A service that keeps restarting** writes a current record at each start,
  before it does any work, so the starts are counted. An update starts each
  service once, an abandoned one twice. One that runs for more than three
  minutes before each end is not seen here. After a short stop of Valkey, the
  services may count as restarting for three minutes more.
- **A scheduler whose every pass fails** keeps its container's heartbeat, but
  after three minutes it stops writing its record, until one pass works. A
  pass with no hint due counts as one that works, and so does one in which a
  single producer failed: that failure is in the log.
- **A busy consumer** also refreshes its record after each task, on the
  task's own connection, so a backlog of short tasks does not make it look
  stopped.
- **A task that hangs** while its lease is still renewed keeps its process
  reporting, so it is not seen here. The task's own time limits, and the
  banner about late work, are for that. In the other direction, a ParishSoft
  promotion renews nothing while it runs, so one that takes more than about
  90 seconds can read "not ok".
- **An update** stops the background services for its backup while web still
  serves, then web itself. The answer is "not ok" from 1½ to 3 minutes
  after the first of them stops until all have reported again, which is no
  longer than the work is really stopped. Web cannot tell a planned stop from
  a fault, and one that lasts is a fault, so the code allows no time for one.
  The runbook says how many failures in a row the monitor waits for, and
  suggests its own maintenance window for a planned update by hand.
- **A process taken away for good** (mail dispatch set to one sender) is
  ignored, here and on System health, once its service's main process has run
  for three minutes without it. A main process ends itself when a second one
  that it did start ends or falls silent, so this hides no fault.
- **The clock** is the database's for every time. If it jumps forward by more
  than three minutes, the services read as stopped until they next report.
- **The disk**
  ([#3768](https://github.com/epiphany40223/parishkit/issues/3768)) is judged
  by System health's own reading and its limit for
  [nearly full](#free-disk-space), when the site may soon stop. The warning
  before that, a low disk, is for the page and the alert: it must wake nobody.
  - **About the limit,** "not ok" lasts for ten minutes after the last
    reading below it, and ends at once with 2 GB more than the limit, as the
    alert does. So space that moves about the limit is one failure, not many.
    Each web process asks at its own times, so the key
    `stewardship:ops:v1:disk-nearly-full`, which ends by itself, holds this
    for all of them; else a monitor could hear now "ok", now "not ok". A check
    that finds the 2 GB deletes the key, so the old failure can't come back.
    Each check costs one Valkey command for this.
  - **A reading that is late, fails or is impossible** is no evidence: it
    begins no "not ok", and one that began before still ends after its ten
    minutes. A slow disk's last reading serves for a minute, as on the page,
    and a disk that hangs shows once it stops the database or a service's
    reports.
  - **With the database's path set elsewhere** the disk is not judged, since
    the site may go on when only the uploaded files or the reports are on a
    full one. System health and the alert still tell of it. If only one of the
    two folders is on a disk of its own, the disk with less free space counts,
    as on the page. What web can't see (above) isn't seen here either.

**What the answer holds.** Two words, and never which part, a version, a time
or a name. It has `Cache-Control: no-store` and sets no cookie of its own. The
reason is on System health while that opens, and in web's process log: one
`request_completed` ERROR with a `failure_kind` that starts `outside_status_`
for each part when it fails, one for a check that passed its 3 seconds
(`outside_status_check_hung`, with the limit and the time so far), which may
never have a result to log, and one INFO, `outside_status_ok_again`, when all
is well. None is repeated while the failure lasts. Each web process logs its own. No ask adds a line to it or counts in
the HTTP metrics; Caddy's access log has its usual line without the address.

**Asking.** GET and HEAD get the same status; any other method gets 405. The
site's ordinary rules hold: Caddy redirects plain HTTP to HTTPS, and only the
canonical host is served. The site takes the body off every answer to HEAD, on
this and any other address, before the web server sees it, and leaves the
headers as they are
([#4266](https://github.com/epiphany40223/parishkit/issues/4266)). Otherwise
the server would log an empty warning for each of them.

**Many asks at once,** a flood included, cost no more than one check. Each web
process checks at most every 15 seconds, with one check at a time on a
connection of its own, and keeps "not ok" as long as "ok". Whoever starts a
check waits at most 3 seconds for it. In that time everyone else gets the last
answer at once, however old it is, so a monitor that asks from several places
hears the same from each. After it, the last answer still serves until it is a
minute old, and then the answer is "not ok" until the check ends. So a dead or
hanging database has at most one asker for each web process, and holds one
request thread for 3 seconds in every 15 or more.

A web process that has just started has no last answer. Until its first check
ends, once in its life and for at most 3 seconds, its askers wait for that
check together; if it takes longer, they get "not ok". There is no limit for
each caller: the answer costs less than any public page.

`/health/live`, `/health/ready` and the container health checks keep their
meaning and stay internal, so nothing is restarted because of `/status`.

### Admin input refusals

Every Admin request whose input is refused leaves an operational log entry
that says what was refused and why
([#1403](https://github.com/epiphany40223/parishkit/issues/1403)). One
event, `admin_input_refused` (schema `refusal`), covers every kind of
refusal, with a closed reason code saying which, so a new kind needs no
migration. A refusal is a 400, 403, 404, 409, 410 or 422 answer to a request
that resolved to an Admin page: a field or form error, a stale page,
unexpected or duplicated form fields, an expired or altered
[review](../ui-conventions/spec.md#review-dialog) preview, a denial, or a
CSRF failure. A page that answers a refusal in place with 200 (such as
Automation access refusing a pairing code) marks its answer as
a refusal, and it is recorded without a status. A 404 for an address
that names no Admin page is not input and is not recorded. A control drawn
[unavailable](../ui-conventions/spec.md#prerequisite-gates) is not a
refusal, since nothing was submitted, and neither is opening a page its
menu greys out right now
([unavailable menu pages](../ui-conventions/spec.md#unavailable-menu-pages)):
that page explains a visit, not refused input. A request forged past either
is a refusal. The
[admin command line](../admin-automation/spec.md#refusal-entry) records its
refusals as the same event.

One shared hook records them: a middleware that sees each Admin response
before it becomes a page for people, so no view makes a logging call of its
own. The reason comes from what the refusal already carries: its closed
`ErrorCode` values and field identifiers; a closed reason code on the
refusal itself, which the shared refusals fix (`stale_page`,
`unexpected_fields`, `expired_preview`, `bad_signature`, `csrf_failed`,
`denied`, and `gone` for a retired action or another campaign's address;
`fresh_authentication_required` stays in the set only so entries written
before [#1547](https://github.com/epiphany40223/parishkit/issues/1547)
still read, and nothing emits it now), or which a refusal names
for itself (such as `campaign_zone_not_parish`, `image_too_large` or the
Off-site backups page's Test access refusals); and the error codes of a
refused form: Django's own (`required`, `invalid_choice`, `max_length`
and so on) and the closed code every validation error of the package's
own forms carries (`too_large`, `quarter_hour`, `financial_period_length` and
so on), which every Admin form records through one shared form base. A
page that answers a refusal with a body of its own (a report's error page,
a page script's JSON answer, an in-place region's refused step) gives that
answer its closed codes, at least the code its status stands for
(`invalid` for 400, `denied` for 403, `stale_version` for 409 and `gone`
for 410; a 404 or 422 has no such code and records its status and any
codes of its own).
A refusal with no reason of its own has reason `unclassified`. When an
exception refused it, `exception_class` names that exception's class; a
form drawn again with its errors has no exception, and names its form,
fields and codes instead. Django's CSRF reason text is never used.
An entry that says nothing about why (reason `unclassified` with no
`exception_class` and no codes) is a defect: under the test settings
(`STEWARDSHIP_REFUSAL_LOG_STRICT`) the hook notes it, never raising, and the
test hook fails the test whose answer made it once that test ends, so every
Admin page's refusal must carry a reason, codes, a
typed error or an exception class, and the existing page tests enforce
it. A page drawn again with a refusal of its own, whose form may or may
not hold errors, gives a default: the code its status stands for, which
restates the status, and any further code the page names (such as
`in_use`), recorded only when no typed error, code of its own or form
error gives one. Production records such an entry as it is.

**Allow-list.** The context holds closed values only, mirrored by
`stewardship_safe_context_v1`. Anything not on the list is dropped, not
redacted:

- `route`, the resolved page name (such as `admin:campaign_create`), never
  the path or query, with `method` and `status`; or, from the command line,
  `command`, its catalog name or a generic verb (`get`, `post`). Every entry
  carries exactly one of `route` and `command`;
- `page`, only with a generic verb's `command` (#2892): the Admin page's URL
  name (such as `delivery_control`), kept only when it is a registered
  page, never a name as typed;
- `form` and `fields`, server-owned form and field names, at most 10.
  `form` is the first refused form's class name in lowercase snake form
  (`CampaignForm` is `campaign_form`). `fields` comes from the form's own
  declared fields, never from the keys a request submitted. A formset field
  keeps its prefix and index (`slots-0-time`), as `web.contracts.FieldError`
  field identifiers allow;
- `codes`, the `ErrorCode` and Django error codes, at most 10. The
  refusal's own typed errors come first, then the errors of every Admin
  form the request validated, as the forms hold them when the answer
  leaves the view. A formset row marked for deletion is left out;
- `reason`, the closed reason code, always present. It also keys the
  sentence [System logs](../admin-portal/spec.md#activity-groups) shows, so
  an entry reads the same in any language and after a message's wording
  changes;
- `exception_class`, only with reason `unclassified`: the exception type's
  own class name in lowercase snake form (`ValueError` is `value_error`,
  `StaleRecordError` is `stale_record_error`), never its module or text;
- `expected` and `actual`, only for reasons whose values are allow-listed
  settings: enum words, IANA zone names, counts, sizes, content types and
  versions (for example a campaign zone refused because the parish's stored
  zone differs). Each is at most 64 characters of `A-Z`, `a-z`, `0-9` and
  `_+./-`, so never an `@`. Only Python decides which reasons may carry
  them; the database checks their shape, not their reason. Two reasons
  carry them: `campaign_zone_not_parish` (the parish's zone and the zone
  chosen, both from the server's zone catalog) and `image_too_large` (the
  limit and the file's size, in bytes);
- `unexpected_count`, for reason `unexpected_fields`, the number of
  submitted field names that are not the form's own, when the check that
  refused them passes what was sent and the names it allows. Those names
  are client-supplied and are never recorded. A field of a refused form's
  own (or one such a check allows) that was sent twice is named in
  `fields`, with the code `duplicate`;
- `mode`, `testing` or `production`, the global mode when the refusal was
  made; and
- `capped`, below.

Identifier values (`route`, `method`, `form`, `fields`, `codes`, `reason`,
`exception_class`) match `^[a-z][a-z0-9_:-]{0,63}$`; `method` is stored in
lowercase. `command` is a catalog name, at most 64 characters matching
`^[a-z][a-z-]*( [a-z][a-z-]*){0,3}$` (such as `login wait`), the same
shape `admin_command_failed` accepts. `page` matches
`^[a-z][a-z0-9_]{0,63}$`, and the database refuses it unless `command` is
`pages`, `get`, `post` or `help`; `admin_command_failed` holds its
`command` and `page` by the same rules (frozen migration 0220). An
action's `page` is unrelated: a page number. Python holds the closed sets, as it
does for `failure_kind`, so a new reason code needs no migration. The
entry's correlation is the request's. Its actor is the signed-in user's
internal `PortalUser` id, never an address; this is the one operational
entry written directly that names an actor, and the writer trigger refuses
one without an actor (see the writer list above). The web code asserts that
id; the column has no foreign key, as on every operational entry. The entry
never holds submitted values, keys, credentials, tokens, codes, email
addresses, names, postal addresses, phone numbers, notes or other free text,
file contents or file names, request bodies, query strings or exception
text.

**Process-log line.** Every refusal, anonymous or capped included, writes
one `admin_input_refused` line to the process log, at the entry's level,
with the same allow-listed keys and nothing else. It names the actor's id
only for a signed-in user. For a signed-in user it is written after the
advisory lock and the count below, because it must say whether the entry
was capped, and before the insert; when a limit stops the lock or the
count, it is written then, without `capped`. An anonymous refusal writes it
at once.
It carries `capped: true` exactly when the entry does (the 30th of a
budget, which is still written) and when the cap kept the entry out.

**Levels.** The reason decides the level, not the status, so the page and
the command line agree:

| Reasons | Level |
| --- | --- |
| `denied` (the fixed reason of `UserFacingDenied` and of the access checks' refusals), `csrf_failed`, and each reason whose cause is server state or configuration rather than the input | WARNING |
| `unclassified` | WARNING when the exception is a `PermissionError` or any subclass of it, INFO otherwise |
| Every other reason | INFO |

Python keeps the WARNING reasons in one closed set.
`audit.log_contract.REQUIRED` requires `reason` on a
WARNING entry
([what went wrong](../background-processing/spec.md#what-went-wrong-and-recovery)).

**Who gets a durable entry.** Only a refusal for a signed-in Admin portal
user is written to the operational log. An anonymous one (a CSRF failure on
the sign-in page, an unauthenticated probe) has the process-log line only,
so public traffic cannot allocate permanent rows, as for the sampled
[sign-in denials](../admin-portal/spec.md#sign-in-activity).

**Cap.** Each actor has two budgets of 30 durable entries per window, one
for INFO entries and one for WARNING entries, so ordinary refusals cannot
use up the room the denials need. A window is a fixed 10 minutes of UTC
database time,
`date_bin('10 minutes', statement_timestamp(), '2000-01-01 00:00+00')`, so
it starts on the UTC hour and every 10 minutes after it whatever the
server's zone. The count computes it from `statement_timestamp()` after the
advisory lock is held, so it agrees with the database time the writer
trigger stamps on the row, rather than with the transaction's start, which
may come before a lock wait. The 30th entry of a budget in a window carries
`capped: true`; later refusals of that
level in that window have the process-log line only. Every durable row is
kept for good, so both budgets bound them. The count and the insert run
in one short transaction that first takes a transaction advisory lock for
that actor and level, so concurrent requests are serialised and the cap is
exact. The count reads only that actor's refusal entries in the window,
through a partial index on (`actor_id`, `created_at`) of
`admin_input_refused` rows.

**Writing.** The durable write runs after the view's transaction has ended,
so a rolled-back view cannot take it with it: the hook writes only when the
request's connection is in no atomic block, and otherwise leaves the
process-log line only. It uses the request's own database connection, in a
new short transaction of its own that sets `statement_timeout` to 2 seconds
and `lock_timeout` to 1 second with `SET LOCAL`, the limits of
`audit.timeouts`. It opens no second connection and does not use
`audit.timeouts`' writer slot. The web login's connection limit allows one
connection per request thread plus three (`database_provisioning`), and a
private connection per refused request could go past it during a burst of
refusals, failing other requests and the readiness probe. The request's
connection is normally still open, because signing the user in used it;
when it is not, Django opens it again within the deployment's
`connect_timeout`. The transaction has three statements: the advisory lock
(waiting at most 1 second), the count and the insert (at most 2 seconds
each). The write therefore adds at most about 5 seconds to a refused
answer, plus that reconnect when one is needed. It never raises, so a
failure to record cannot change the answer. When a limit stops it, the
entry is not written durably, and the process log records a WARNING
`task_timed_out` naming the limit (`refusal_log_write`), the limit and the
elapsed seconds, after the refusal's own line. That record stays in the
process log only, one of the
[exceptions to the durable entry](#observability-and-health) above.

**Streamed pages.** A refused page drawn again as a streamed response
under its campaign read guard (a report's filters refused at their field,
[#1332](https://github.com/epiphany40223/parishkit/issues/1332)) still
holds the guard's read-only transaction when it leaves the view. The hook
builds its record then, from the same response, and writes the line and
the entry when the response closes, after the guard has ended that
transaction ([#1484](https://github.com/epiphany40223/parishkit/issues/1484)),
under the request's correlation id. Each refusal is still written once:
a response that is not streamed is written at once, as above. The web
server closes a response whether its stream finished or the person's
browser went away, and a stream stopped by the read guard's deadline is
closed too, so those still leave the entry. Only a server process that
stops before closing the response loses the record, line included.

**Not duplicated.** Refusals that already leave a record keep it and get no
second one: refused sign-ins (`admin_login_refused` and the sampled
`admin_login_denied`) and refused automation sessions (`automation_session_refused`). The code
that writes such a record marks the request or response as already
recorded, and the hook skips a marked one, so each of those paths gives
its own record and no `admin_input_refused` entry or line. Debug logging is unchanged, and the
browser sends no report of its own: the server already knows every refusal
it makes.

**Not an audit event.** A refusal changed nothing. An audit record is
written in the owning transaction, which a refused request often rolls
back, carries ownership rules that do not fit, and is the record of
effects, which refusals would flood.

**Retention.** The operational log has no deletion path: its immutable
guard refuses UPDATE and DELETE, and the cleanup jobs under
[temporary retention](#temporary-retention-and-housekeeping) never touch
it. Refusal entries are therefore kept indefinitely, like audit
events ([retention and deletion](../data/spec.md#retention-and-deletion)).
That is why they hold closed values only, only for signed-in users, and
under the cap. If their volume ever needs a retention rule, that rule is a
separate change with its own migration.

### ParishSoft data age and connection

"Fresh ParishSoft data" used to mean only that ParishSoft had answered
recently: an empty quick update promoted a snapshot and reset the 30-minute
staleness clock, while ParishSoft's change list returned nothing for every
query ([#510](https://github.com/epiphany40223/parishkit/issues/510)). Three
facts replace it, everywhere the system describes or alarms on ParishSoft
data. The facts come from records already kept: each snapshot's kind, start
and promotion, each refresh run's outcome, and the slot decision records
(skipped and held). Quick updates (delta refreshes) were removed in
[#1147](https://github.com/epiphany40223/parishkit/issues/1147) (see
[quick updates removed](../background-processing/spec.md#quick-updates-removed)),
and a stored schedule's quick settings play no part in any of these facts.

- **Last full refresh.** The start time of the newest promoted full
  refresh. Only this drives the alarm below, because only a full refresh
  re-reads everything.
- **Data as of.** What pages, report emails and the command line show: the
  start time of the last full refresh. Until #1147 a later quick update
  that changed at least one record also moved it, and the page could show
  both times.
- **Connection.** Whether ParishSoft answers. Only refresh runs that
  actually called ParishSoft count, scheduled or manual; a
  refresh cancelled because a newer one superseded it, a held or skipped
  slot, a run refused before calling ParishSoft, and a quick update
  retired without calling it (#1147) are not attempts. A refresh refused
  because too much changed did get its answer, so it counts as one, at the
  time it was refused, not as a failure
  ([#4152](https://github.com/epiphany40223/parishkit/issues/4152)). One
  line is shown, the first that applies:
  1. "Failing since 09:15" when the newest attempt failed; the time is the
     start of the earliest failed attempt after ParishSoft's newest answer.
  2. "Not checked since 02:00" when no attempt has succeeded within the
     schedule's longest gap between two full times plus the lateness
     margin; the time is the newest success. Time during which
     scheduled refreshes were held for a send or skipped around a Family
     email does not count toward that gap, so a send alone never makes the
     line read "not checked".
  3. "Working" with the time ParishSoft last answered. A past quick update
     that found nothing new and so was recorded
     [unchanged](../data/spec.md#source-snapshot) instead of promoted
     counted as an answer.

  Connection problems keep their existing alarms (repeated refresh failure,
  a refused organization or a refused large change); the connection line
  adds no new alarm.

**When data is out of date.** The **overdue full slot** is the first
counted scheduled full due time (see below) after the last full refresh's
start. The data is out of date when that slot is more than the **lateness
margin** overdue. The margin is the deployment's existing
`source_stale_seconds` (30 minutes by default), which now means "how late a
scheduled full refresh may be", not "how old the data may be" (#510
changed its meaning). A due time counts only if:

- it is a full time of the effective
  [refresh schedule](../background-processing/spec.md#refresh-schedule) in
  the applied configuration;
- it falls after the current schedule first became effective, so saving a
  schedule never alarms at once over times that were not yet scheduled. That
  is the activation of the earliest configuration in the latest unbroken run
  of activations whose schedule settings equal the current ones, found the
  way `initial_source_at` in `source/health.py` finds a tenant's first
  activation; other configuration changes do not move it;
- its slot was not recorded as
  [skipped around a Family email](../background-processing/spec.md#skipped-around-family-emails).
  A window never stays open past its email's due time plus the two-hour send
  allowance, so a stuck or retrying send cannot keep refreshes skipped and
  the alarm silent; from then on held refreshes count as due, with the
  bulk-send hold's allowance; and
- it did not fall while a go-live was
  [holding scheduled refreshes](../background-processing/spec.md#refreshes-wait-for-go-live).
  The hold starts when the Administrator starts a go-live attempt and lasts
  at most 3 hours; once it ends, held slots count as due again, with the
  lateness margin measured from the hold's end.

With the nightly refresh alone at 02:00, the data is out of date at 02:30 if
that refresh has not promoted. With full refreshes at 00:00 and every two
hours from 08:00 to 20:00, a missed 10:00 refresh is reported at 10:30. The
source-staleness alarm (`source_stale`) sounds on exactly this condition,
and the [bulk-send hold](../background-processing/spec.md#daytime-refreshes-wait-for-a-bulk-family-send)
measures its allowance from the same point. Its recovery requires a
promoted **full** refresh with no newer failure; before #510 any promoted
snapshot, including an empty quick update, recovered it.

**Changing the schedule never hides a late refresh.** A full slot is
**already overdue** when its due time has passed and no full refresh that
started at or after that due time has promoted, whether or not the lateness
margin has run out yet. If one is already overdue (or held) when a new
schedule takes effect, it stays the overdue slot until a full refresh
promotes, so saving a schedule cannot silence or reset the alarm; only the
new schedule's own due times before it took effect are ignored. The old slot
may not be a time of the new schedule, so the scheduler could never create
it. Instead, the first scheduler loop under the new schedule requests a
**schedule-change catch-up**: one full refresh with cause `catch_up`, due at
the instant the new schedule took effect, its slot key derived from the
scope, time zone, cause and that instant, with no configured time. Its tick
stores the nightly time in the required `nightly_time` column, as a quick
update's did. The tick guard admits at most one, at exactly that instant,
which it finds in SQL by walking the configuration activations, as
`initial_source_at` does. It is treated as a daytime full refresh: a send in
progress holds it by its cause, recorded as held, and then it runs as the
catch-up with the hold's allowance. If the guard refuses it (the
activations moved between the scheduler's decision and its insert), only the
catch-up is rolled back and logged once; the loop's other slots still run.
Two edges are accepted rather than prevented: a catch-up requested while a
full refresh that started before the change is still running, which then
runs one extra full refresh; and a second schedule change before any full
refresh promotes, which requests a second catch-up at the second instant.
Both cost one extra full refresh and never hide a late one. The refresh
status on the settings page also says when a full refresh is more than the
lateness margin late and not running, and offers **Run a full refresh now**
beside that notice.

For example, the old schedule has full refreshes at 00:00 and every two
hours from 08:00 to 20:00, and a send that started at 09:30 is holding the
10:00 full refresh. At 10:05 the Administrator switches to the new default
(the nightly refresh at 02:00). The 10:00 slot is
already overdue and stays the overdue slot. The first loop under the new
schedule requests the catch-up due at 10:05; the send holds it, so it is
recorded as held and the hold's allowance continues (the alarm waits until
12:30). When the send ends at 11:00, the catch-up runs and promotes at
about 11:07, and the alarm never sounds. The next
scheduled full refresh is 02:00 tomorrow.

**What uses which fact.**

- The alarm, the bulk-send hold and the Admin home page's problem line use
  the last full refresh and the out-of-date rule.
- Home, the refresh page, the ParishSoft page and report emails (their
  saved copies), and so the command line's reads of those pages, show
  "data as of" and the connection line, and, when the data is out of
  date, which scheduled refresh is late and by how long, or that a bulk
  Family send is holding it. The System health page's
  [ParishSoft refresh panel](../admin-portal/spec.md#parishsoft-refresh-panel)
  shows the same.
  `pk-stewardship health` reports only dependency checks and does not
  carry these facts.
- The settings page no longer refuses a schedule for its gaps: it states the
  longest wait for new data and when the alarm would sound (see
  [cost and freshness summary](../admin-portal/spec.md#cost-and-freshness-summary)).
- Before Start, Go live requires a completed full refresh of the
  current organization and campaign window, of any age: one merely older
  than `source_stale_seconds` does not block Check or Start, because Start
  queues the go-live's own refresh. After Start, the go-live's
  checks require the attempt's refresh (or a later full refresh) and expire
  at the attempt's hold end instead; see
  [freshness during a go-live](../admin-portal/spec.md#go-live-page).

Pages show these times in the browser's time zone and email and the command
line in the parish's, each sentence in one format, for example "ParishSoft
data as of Tue 8:00 AM. Connection: working (last answered 10:15 AM)." and
"The 10:00 AM full refresh is 45 minutes late."

## Automated tests

Normal CI requires no real ParishSoft, Google, email, Slack, backup, or other
external credential and makes no live network calls. Dependencies are injected
and external responses use fakes/redacted fixtures.

Code that starts, limits or signals processes, the operator scripts
included, follows the ParishKit
[process-safety rules](../../process-safety/spec.md), and a test that can
reach a kill path stubs it or runs isolated
([PS-R-017](../../process-safety/spec.md#tests)).

Every full CI run measures coverage; a pull request's run does not
([#4088](https://github.com/epiphany40223/parishkit/issues/4088)).
Decided by the Administrator on December 28, 2026. So a change that
takes coverage below a floor fails the next full run, not its own, and no
release ships without a full run that measured. A pull request that runs every
database test must still prove that each ran exactly once, by the same checks
as a full run
([what the gate checks](../../../guides/stewardship-test-efficiency.md#what-the-coverage-gate-does)).

Every full CI run of Stewardship starts the site in all eight operational
scenarios: a configured site, first setup, completed setup and cancelled
setup, each in the development and the Production topology. A pull request
that changes only pages, help, documents and tests runs at most two of them:
completed setup in the Production topology, with backup and restore, and a
configured development site
([#4127](https://github.com/epiphany40223/parishkit/issues/4127)).
Decided by the Administrator on December 28, 2026. So a start-up fault that
shows only in one of the other six fails the next full run, not that pull
request, and no release ships without all eight
([which paths qualify](../../../guides/stewardship-test-efficiency.md#two-operational-scenarios-on-pull-requests)).

Every full CI run of Stewardship also makes one whole update with the real
updater and runs the runtime and provisioning container tests. The same pull
requests leave both out, unless they change a file that these tests load;
their image is still built, started and smoke-tested
([#4271](https://github.com/epiphany40223/parishkit/issues/4271)).
Decided by the Administrator on December 29, 2026. No release ships without
both
([what the gate accepts](../../../guides/stewardship-test-efficiency.md#compose-cores-two-long-steps-on-pull-requests)).

`pytest-cov` measures `src/parishkit/stewardship` plus the exact shared
`src/parishkit` module paths listed in the checked-in
`coverage-stewardship.toml` manifest. The manifest may add shared modules but
cannot remove the stewardship package; missing, duplicate, non-Python, or
out-of-repository paths fail CI. Any shared module implemented or materially
extended for stewardship must be added to the manifest in the same change;
pre-existing unrelated tools remain excluded.

Coverage runs with branch measurement. A full CI run reads machine-readable
coverage output and independently requires at least 80% line coverage and at
least 80% branch coverage across the combined manifest scope; a blended
percentage cannot mask either failure. Authorization, Family credential verification and
access-token exchange, submission transaction, three-way reconciliation,
outbox idempotency, ParishSoft publication, encryption/signing-key rotation,
secret replacement, rate limiting, and purge state transitions receive
exhaustive branch-oriented tests.

Required suites include:

- direct-activation catch-up tests at 5,000 Families with many overdue schedules,
  measuring confirmation/global-lock duration and concurrent Family response
  latency against architecture targets. Assert a constant-size demand/task
  insertion rather than per-Family materialization during confirmation. Test
  bounded batches even for one large coalescing group, atomic checkpoints,
  repeated activation/lost hints, worker restart, changed schedules/eligibility,
  competing scheduler/source producers, close/restore/pause races, hold-aware
  dispatch, and unfinished-demand archive/purge exclusion. Final completion
  must release only its own hold with no duplicate semantic delivery;
- Family-form concurrency tests for unrelated versus relevant source promotion,
  canonical equivalence, household/Member and Ministry-option additions/removals,
  financial changes, disabled sections, relevant form-definition changes, and
  another effective Family response. Verify trusted session-bound baseline
  reconstruction, forged/expired reference denial, source-pin/compaction races,
  pin transfer on commit, promotion/Submit serialization, current eligibility/
  campaign checks, and a stale Submit put onto the current form (the last
  page's answers, untouched records keeping their newer value) without storing
  drafts or exposing inaccessible data;
- offline Admin-recovery tests for sole-account rename/deactivation, an
  existing lower-role user as target (a Staff user with and without the Family
  pledges designation), a new user as target, and preservation of
  other users/unrelated configuration. Verify host-profile-only invocation,
  narrow installer mounts, startup mutual exclusion, confirmation, stale
  digests, uninitialized/mismatched configuration refusal, crash/resume
  idempotency, session/OAuth revocation, durable audit/security notifications,
  unchanged campaign/maintenance gates, and mandatory normal Google login.
  No test or command may mint a session or rebind an existing Google account;
- exhaustive TaskRun/ScheduleOccurrence transition tests using the canonical
  background tables, including rejection of every unlisted edge and idempotent
  repeated commands. Check each state against archive, purge quiescence,
  schedule replacement, and recovery; cover abandoned-owner fencing, unknown
  external effects, terminal failure versus semantic coverage, concurrent
  explicit retry deduplication, linked attempts with unchanged occurrence/
  delivery identity, and immutable prior failure/uncertainty history;
- MAC-key tests that collision-only keys never enter authentication lookup;
- campaign read-guard tests that hold a report or a download open and prove
  that export-file removal (expired files and Testing cleanup) waits for its
  shared guard, and that new readers are refused while the exclusive guard is
  held. A lock timeout leaves the files intact for a later retry. Cover lazy
  queries, streaming transaction scope, response deadlines, guard-connection
  loss, multi-campaign lock order, cancellation, and refusal of a `purging`,
  `purge_cleanup_failed` or `purged` campaign while the database admits those
  states ([#145](https://github.com/epiphany40223/parishkit/issues/145));
- download-capacity tests across multiple web processes, restart/rollout
  overlap, and slow clients. Saturate the download limit while running the
  reference Family workload and background jobs; verify interactive response
  targets, reserved connection/web execution capacity, prompt retryable busy
  responses without file bytes, and no pool spillover. Exercise disconnects,
  timeout/connection loss, stale admission leases, and export-cleanup
  drainage to prove slot recovery never precedes guard/stream closure. Reject
  conflicting pool and timeout configurations, including overridden deadlines;
- pure unit tests for validation, normalization, dates/DST including
  midnight-gap/fold campaign boundaries, money, percentages, role precedence,
  state machines, merge/diff, report calculations, and export escaping;
- scheduler/transaction tests for idempotent campaign-boundary occurrence
  creation, exact interval gating despite state lag, start/close lock races,
  end-date replacement, retry, and overdue recovery after scheduler outage;
- recovery tests for close-before-start delivery when both boundaries are
  overdue, atomic ordered restore catch-up, and re-emission of lost broker
  hints for already-existing due records without redispatching unknown mail;
- second-campaign refusal tests proving that no draft can be created while
  the deployment has a current campaign;
- report security tests for non-identifying cursors, requester/scope reuse,
  application-only file serving, and owner-only storage without a proxy mount;
- outbox tests for paused direct receipts without schedule membership, durable
  hold/version restoration, resume cancellation, and stale dispatch hints;
- source-compaction integration tests for every age/anchor tier, each protected-
  reference class, promotion-lease exclusion, a late reference winning under
  row locks, idempotent restart, payload garbage collection only after the last
  reference, and coherent reconstruction of every retained snapshot;
- participation-fact integration tests for idempotent rebuild hints, interrupted
  generation invisibility, exact-input atomic publication, pinned generation/
  source protection, deterministic recalculation, and drift detection;
  fake-clock tests cover burst/sustained debounce, claim/completion races,
  duplicate hints, recovery preserving newer demand, fixed pinned cutoffs and
  priority, and prevention of interactive-pointer regression;
- fact-compaction tests for many successive generations and both population
  scopes, the run within each refresh, bounded batches, and crash/retry idempotency.
  Preserve current/stale-display, pinned, building/recoverable, and actively
  consumed generations; race cleanup against pointer publication, new pins,
  reader selection, drift verification, and task claims. Verify that
  deleting an ended export's file alone releases no pin and discarding its
  saved data does, purge/restore gates block
  ordinary compaction, removed generations cannot be partially served, and
  task/audit history plus underlying submissions/protected source inputs are
  unchanged. After protection ends, eligible daily rows are reclaimed;
- archive/Return tests for report email sends due by archive and not yet
  settled or materialized, report sends still to come, explicit audited skips, empty/no-recipient coverage, coalesced
  replacements, failed and unknown deliveries, and new input racing final
  inventory verification; verify scheduler retries, schedule revisions, and
  unarchive/reopen do not resurrect resolved coverage or suppress newer inputs;
- reopen preparation tests for interrupted batches, idempotent retry,
  cancellation, changed source/eligibility/configuration/key inputs, stale
  completion, exact Family coverage, and rejection of inactive generation
  tokens by lookup/dispatch; measure final confirmation at reference scale and
  prove it performs no token-generation/encryption/per-Family insertion work;
- Django request tests for every role/denial/object-scope and CSRF/session
  boundary;
- authentication tests proving that only a user's exact normalized address
  admits a person, at that user's role level, and that no hosted-domain claim
  or email suffix grants a role;
- configuration-authority tests for canonical YAML, schema migration, stale
  base-digest denial, immutable version/manifest activation, crash at every
  installer checkpoint, exact YAML/database digest recovery, fail-closed
  unexplained mismatch, and rollback-as-new-version;
- administration-login tests for early-middleware token-bucket and specific
  application thresholds, trusted source address handling, rejection before
  OAuth state/session allocation, keyed identity counters, progressive
  `Retry-After`, distributed-abuse notification, recovery after window expiry,
  fail-closed limiter-store outage, empty-window recovery after counter loss,
  and denial-counter namespace reset after an authorizing rule change without
  clearing IP counters;
- security tests for Family code normalization, reduced-alphabet generation,
  full-A-Z lookup candidates, malformed-attempt accounting, IP/code-pair and
  per-IP throttling, distributed-guessing detection and recovery, successful
  access during an attack from other addresses, fail-closed limiter-store
  outage, continued opaque-token access with 120-per-minute/burst-30 limiting
  and bounded per-process fallback, generic/audited invalid-token handling,
  access-token exchange and revocation plus digest uniqueness/index use,
  MAC dual-read rotation/backfill/cross-key collision/retirement, encryption and
  signing-key rotation/migration/retirement, target-key-sealed secret staging,
  expiry/destruction, cross-target claim denial, consumer fingerprint
  acknowledgement, absence of plaintext from storage/logs, and atomic secret
  replacement rollback;
- distributed Family-code detector tests proving that 100 invalid attempts
  from 20 IPs within five minutes trigger even when candidates repeat, while
  either unmet threshold does not trigger; include limiter-rejected attempts
  exactly once, boundary expiry, diagnostic-only candidate diversity, and
  deduplicated WARNING/CRITICAL escalation and recovery;
- shared-network Family-code tests covering distinct Families behind one IP,
  successful requests below its failure limit, enforcement at 100 failures per
  ten minutes, the independent five-failure IP/code-pair limit per 15 minutes,
  configured overrides, and recovery as each sliding window expires;
- restore-review tests that neither a restore nor its release writes a Family
  code or link, that a repeated `restore-begin` keeps the open review while
  another restore starts a new one, that ambiguous attempts are not resent
  automatically, and that a held email is sent only when an Administrator
  chooses to send it again;
- real-credential Testing tests for
  [#205](../architecture/spec.md#production-safety-with-real-testing-credentials): a real
  code and link sign in during Testing into a Testing session of the current
  rehearsal and, unchanged, after go-live; the draft's population run makes
  a link for every Portal-eligible Family or none, as the worker login,
  without upgrading the runtime lock, and a failed link step lets the
  refresh commit; a go-live started before the draft had links gets them
  from its own refresh; Testing Family mail
  carries them and reaches only the Testing recipient; Start go-live ends
  Testing sessions but changes no code, fingerprint, generation or token;
  Confirm Production releases the go-live gate with the same generation and
  is refused while Testing data or a current rehearsal remains; Stop
  go-live, Cancel go-live, going live again, restore and the upgrades keep
  them; cleanup never selects them; Testing submissions made with them
  never count as live; Production test sends carry only placeholders;
  unsent rehearsal-sealed Testing mail is cancelled by dispatch after the
  upgrade, and the upgrade fails closed, changing nothing, while any is
  `submitting` or `delivery_unknown`; links are made on a draft that
  already has a rehearsal and Testing data; and rehearsal codes and
  `test.` links are refused in both modes after it;
- reusable-token tests for digest-only exchange, public-key sealing,
  dispatch/rotation-only private-key mounts and decryption, failure to decrypt
  from web/general-worker service profiles, repeat-mail rendering,
  ineligibility/reactivation, and ciphertext destruction plus new-token
  issuance across close/reopen;
- code-report tests for Admin/Staff-only direct display, exact-code lookup,
  no-store responses, bulk CSV/XLSX/PDF inclusion, report/export audit without
  code values, denial to Ministry leaders, continued availability during
  limiter-store outage, and manual-code inclusion in the no-deliverable-email
  mail-merge export;
- security-content tests using sanitizer allow/deny corpora, upload signature
  and media-type rejection, image re-encoding/decompression bounds, and
  template placeholder validation for both correct substitution and unknown-
  placeholder rejection;
- session tests distinguishing passive heartbeats from the untrusted activity
  keepalive, including CSRF enforcement, hostile-client rate limiting, idle
  renewal, empty payload enforcement, and absolute-expiry denial;
- PostgreSQL integration tests for constraints, transactions, concurrent
  submissions, task claims, source-mutation lease fencing/heartbeat/takeover,
  stale-owner promotion/PUT denial, snapshot promotion, publication, and purge
  rollback;
- worker tests for retry/idempotency, partial failure, missed schedules, and
  abandoned-task recovery, plus schedule replacement/removal races proving
  atomic cancellation, sealed-credential scrubbing on every terminal outbox
  state, direct-activation coalescing, and cross-revision fulfillment;
- Valkey integration tests using the production major/minor line for Celery
  broker delivery, cache operations, atomic sliding-window/token-bucket scripts,
  expiry, restart with accepted counter loss, and fail-closed outage behavior;
- email rendering/routing tests for live/testing/recipient/privacy behavior,
  provider acceptance followed by timeout, provider-status reconciliation,
  idempotent safe retry, unresolved `delivery_unknown`, authorized resend, and
  immutable operational-notification classification/bypass in Testing;
- delivery-pause race tests for pre-provider recheck, continued live submission,
  held receipt creation, immutable operational/test exemption, no Testing
  reroute, atomic backlog coalescing/resume, close-during-pause cancellation,
  and post-close held-message release/cancellation before archive;
- browser tests for setup, Admin/Staff/leader workflows and the full responsive
  Family path, including stale submit and repeat visit;
- browser and authorization tests proving that user changes (New, Edit,
  Delete and Import Ministry leaders) save only through Review and Apply,
  while enforcing CSRF, optimistic concurrency,
  current-Admin authorization, last-Administrator protection, and complete
  audit records; that the Users tables sort in place; and that their pages
  have no horizontal page scroll at 320 px and 1280 px;
- users-upgrade tests proving the preview and the conversion agree, and that
  the conversion refuses to leave no Administrator; a stale base digest
  is refused and never silently rebased past the last-Admin or CSRF guards;
  the function-swap migration and service startup refuse an unconverted
  configuration, a failed or refused conversion leaves the services down, and
  a repeated or resumed conversion is a no-op; every pre-upgrade
  Administrator signs in as Administrator afterwards, a confirmed
  Administrator list that differs from the preview is refused, and offline
  Admin-access recovery works on a converted configuration;
- limiter tests proving that pre-verification IP rejections contribute once
  without OAuth state allocation, provider calls, raw token retention, or
  duplicate counting, and that post-verification identity-limit rejections
  contribute once after signed identity validation without retaining raw
  callback/provider tokens;
- accessibility automation plus keyboard/screen-reader-oriented manual checks;
- CSV/XLSX/PDF/PNG structure/content tests without committing generated reports;
- backup/restore manifest and isolated restore smoke tests, including
  uncertainty-window inventory, newly discovered Families, atomic release-time
  hold creation, catch-up suppression, assumed-delivered accounting, and
  duplicate-aware authorized resend; and
- Compose startup, health, migration, bind-mount reload, and production image
  smoke tests, including proof that both internal health routes succeed, an
  authenticated internal `/metrics` request succeeds, missing/invalid metrics
  credentials fail without disclosure, and Caddy does not proxy any of the
  three internal paths even with a valid metrics credential.

## Acceptance scenarios

At minimum, end-to-end tests demonstrate:

1. Empty deployment through bootstrap/wizard, aborted wizard rollback, restored
   deployment startup with Family access gated, restricted maintenance refresh/
   test-send/hold work while ordinary work remains blocked, and atomic Admin-
   approved release of restored `draft`, future `scheduled`, current `active`,
   expired-to-`closed`, already `closed`, and no-current cases, matching the
   Admin restore mapping. (The archived and purge cases are retired with
   archive and purge, #145; the mapping keeps them only while the database
   admits those states.)
   First-Admin setup additionally proves that watchdog/expiry cleanup
   prevents a late worker from restoring discarded staging. A simulated two-hour overrun is treated as a failed/stuck import and
   leaves redacted diagnostic correlation for operator investigation.
   Wizard and later Admin edits additionally prove that authoritative YAML and
   the active PostgreSQL snapshot expose one matching digest, every induced
   installer interruption is recoverable without partial configuration, and
   sealed credential replacement cannot be claimed by the wrong target.
2. Google allow/deny by user email only, the role ladder, last-Admin guard,
   immediate role revocation after applied-YAML activation, and immediate
   Administrator grants upon activation with durable dashboard event and
   preexisting-Admin notification/retry; Ministry scoping from ParishSoft
   roles, user deletion and demotion through configuration requests, and the
   users upgrade from sign-in rules (#952).
3. Testing email rerouting, the Family-facing Testing banner,
   segregated test submission, blocked transition with in-flight test delivery,
   aggregate creation, go-live admission gating, resumable bounded cleanup of
   test submissions/outbox detail, irreversible cancellation semantics, short
   atomic final activation, structural lock, pre-start `draft`-to-`scheduled`,
   in-interval direct `draft`-to-`active` with exactly-once live catch-up, and
   at/after-close rejection on Production transition;
   guarded pre-start withdrawal cancels future live work, returns atomically to
   Testing/draft, and unlocks structural settings, while an active campaign and
   unresolved provider-submitting/delivery-unknown work cannot be withdrawn.
   Production readiness locks the Campaign time zone snapshot; later Parish
   timezone changes do not alter its boundaries, schedules, report emails, or
   historical report buckets.
4. Full refresh success, interrupted/invalid load retaining prior truth,
   new/inactive/reactivated Family behavior, and non-overlap/manual coalescing;
   compaction at every retention boundary preserves every protected reference,
   retains deterministic anchors, remains idempotent after interruption, and
   reconstructs each uncompacted snapshot exactly.
5. No-change Family submission, every census field, proposed/terminal Member,
   Ministry request, zero/positive pledge, additional information, repeat
   submission, and stale concurrent submit.
6. Upstream catches up, three-way conflict, Admin edited approval, preflight,
   partial ParishSoft write failure/retry, read-after-write, and unsupported
   manual resolution.
7. Every report's access, counts/percentages, inactive/test exclusion, privacy
   columns, filters, consistent historical/current participation-chart scopes,
   atomic/pinned CampaignDailyFactSet generation and drift verification, chart
   parity, and CSV/XLSX/PDF/PNG output.
8. Missed initial/reminder/digest occurrence, per-Family and report email
   recovery coalescing, worker/broker restart, systemic email failure,
   deduplicated CRITICAL notification, active-campaign delivery pause with
   continued live submission and held receipts, pre-provider race checks,
   atomic coalescing/resume, and post-close held-message resolution.
9. Closed campaign explicit reopen directly to `active`, atomic access-token/
   Production activation, no replay of work skipped while closed, and refusal
   of any second campaign
   ([One campaign per installation](../spec.md#one-campaign-per-installation)).
10. Retired: campaign purge, with archive, unarchive and Return to Testing, left
    the design with the single-campaign decision
    ([One campaign per installation](../spec.md#one-campaign-per-installation));
    the number is kept so later scenarios keep theirs.

## CI and local validation

The existing required commands remain:

```text
python -m ruff check .
python -m ruff format --check .
python -m pymarkdown --config .pymarkdown.json scan $(git ls-files '*.md')
python -m pytest
```

CI adds the coverage threshold, migration drift check, frontend static/build
check, browser/accessibility job, Compose smoke job, and image build/scan. Fast
unit checks remain useful locally; slow integration/browser/container jobs are
documented and reproducible before a pull request is considered complete.

See also the [local laptop environment](../local-environment/spec.md) for
exercising a change end to end in a production-shaped deployment on a laptop
before it reaches Production; it adds fast, database and rendering tests to CI
but no Docker run.
