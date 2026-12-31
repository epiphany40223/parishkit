# Stewardship deployment runbook

This runbook is the operator's path from an empty Linux host to a running
Stewardship deployment, and from one release to the next. It is the
deployment, first-install and upgrade runbook the
[v1 launch scope](../plans/stewardship/v1-launch.md#launch-critical-remaining-work)
requires (item 3). It orders and cross-links the normative procedures rather
than restating them: the [runtime operator guide](stewardship-runtime.md) owns
each command's exact behaviour and refusals, the
[deployment settings reference](../development/stewardship-deployment.md) owns
the YAML fields, and the [release image guide](stewardship-release-image.md)
owns how the image is published and retargeted. Where this runbook and a
linked guide disagree, the linked guide is right; fix the runbook. Outages,
delivery pauses and unknown deliveries during the campaign are the
[launch runbooks](stewardship-launch-runbooks.md); backup and restore are the
[backup runbook](stewardship-backup-runbook.md).

Nothing here authorizes a release, a deployment or a Production activation by
itself. A human authorizes each release before its release pull request is
merged
([Versioning and releases](../specs/intro/spec.md#versioning-and-releases)),
installs on the production host, and approves the launch at the pre-launch
gate.

## Before you start

The host is one Linux virtual machine with a supported Docker Engine and
Compose plugin (step 3 of the backup runbook's
[list](stewardship-backup-runbook.md#upgrading-to-the-contract-release) names
the oldest of each), reachable from the Internet on TCP 80 and 443 only.
Everything else (SSH, the Docker socket, PostgreSQL, Valkey, the application's
port 8000) stays closed at the host firewall; the rendered topology publishes
no other port. Create the DNS `A` record for the public hostname before the
proxy starts, because Caddy obtains its certificate from Let's Encrypt on first
start and needs the name to resolve to this host. Publish no `AAAA` record:
the rendered ingress network has no IPv6, so Docker would forward every IPv6
visitor from one bridge address, and the per-address sign-in limits would
treat all of those Families as one client and start refusing them.

The operator tools reach the host over ssh with a post-quantum key exchange
only, never a classical fallback
([operator ssh key exchange](../specs/stewardship/operations/spec.md#operator-ssh-key-exchange)).
Both the host and the machine you run the tools from need OpenSSH 8.9 or
newer (Ubuntu 22.04 has 8.9, 24.04 has 9.6); check each with `ssh -V`.
`ssh -Q kex` on your machine must list `mlkem768x25519-sha256` or
`sntrup761x25519-sha512@openssh.com`. Otherwise every tool stops at or
before its first connection with one of these errors:

- `This machine's ssh knows no post-quantum key exchange` means your
  machine's OpenSSH is too old or lacks them: upgrade it. Nothing was
  connected to.
- `Unable to negotiate with HOST port 22: no matching key exchange method found. Their offer: ...`
  (ssh's status 255, followed by the tool's own explanation) means the host
  offers no post-quantum key exchange: upgrade its OpenSSH, or remove the
  `KexAlgorithms` line in its `sshd_config` that leaves them out.

The [Google setup guide](stewardship-google-setup.md) walks through every
Google item below, click by click.

Collect, outside the runtime root and outside the repository:

- The **image digest** of the release to install, copied from the GitHub
  Release's notes as the complete
  `ghcr.io/<owner>/<repository>/stewardship@sha256:<64 hex>` reference. The
  release workflow writes that line when a release is made (its tag is
  `stewardship-vX.Y.Z`, or `vX.Y.Z` up to 1.23.0); an image
  tag such as `:1.2.3` is never deployed, only the digest. The package has
  been public since 2026-11-29, so a host pulls it anonymously and needs no
  registry login (before that date it was private, and a host needed a
  short-lived `read:packages` login; see the
  [release image guide](stewardship-release-image.md#the-image-is-published-by-the-release-tag-and-only-then)).
- The **deployment YAML**: schema version 1, `profile: production`, the HTTPS
  `public_origin`, `trusted_proxy_hops: 1`, and the absolute `paths.root`.
  Every field, default and validation rule is in the
  [settings reference](../development/stewardship-deployment.md#schema-version-1).
  Keep it in an operator-controlled place, with a copy off the host beside
  the backup's private key: restoring onto a new host needs it, and no
  backup set holds it. It holds no secrets. The offline
  commands read it as UID `10001`, so it must be readable by that user (for
  example mode `0644`). Set every field now, `operational_alerts` too: an
  installed site can change only the
  [few that an update takes](../development/stewardship-deployment.md#changing-the-yaml-of-an-installed-site).
- The **Google OAuth client** (web application type) whose authorized
  redirect URIs are on the public origin, exported as JSON with only
  `client_id` and `client_secret`, with the authorized redirect URI
  `<public origin>/admin/oauth/callback`; the initial Administrator's Google
  address; the ParishSoft API key and its organization; the Google Workspace
  mail account; and, optionally, a Slack bot token and channel ID. The OAuth
  client is the one file placed on the host by hand. The initial
  Administrator's Google address is given to the bootstrap command
  (`--admin-email`) during
  [first database and application startup](stewardship-runtime.md#first-database-and-application-startup).
  The rest are entered through the setup wizard and installed by the
  credential installers, not copied onto the host by hand. The Google Cloud
  project the OAuth client belongs to needs its audience, publishing status
  and scopes set as the
  [Google sign-in project](#google-sign-in-project) section below describes.
- The **Google Workspace mail account**: a service account with a JSON key,
  authorized for domain-wide delegation with the scope
  `https://mail.google.com/`, and the real mailbox it sends as (the
  delegated address). Google can take up to 24 hours to apply the
  delegation, so authorize it a day before the setup wizard. The
  [README's Google setup](../../README.md#google-cloud-and-google-workspace)
  walks through the Cloud project, the service account, the delegation and
  the delegated user; stewardship needs only the Gmail scope above, plus
  `https://www.googleapis.com/auth/drive` if the optional
  [off-site backup copies](stewardship-backup-runbook.md#off-site-copies-to-google-drive)
  are turned on.
- The **Google Workspace SMTP relay service**, turned on for the host's
  fixed public IP address. Stewardship sends every email through it,
  signed in as the delegated mailbox, and a change can take Google up to
  24 hours to apply, so set it up a day before the setup wizard. Turn on
  comprehensive mail storage too, so relayed mail keeps its copy in the
  mailbox's Sent folder. The
  [Google setup guide](stewardship-google-setup.md#turn-on-the-smtp-relay-service)
  gives the Admin console steps.
- **SPF, DKIM and DMARC** for the From address's domain, or many invitations
  can land in spam. They can take several days, so start at least a week
  before the first invitations: see the
  [Google setup guide](stewardship-google-setup.md#set-up-spf-dkim-and-dmarc).
- A newly generated deployment UUID, recorded where the operators keep it.
  Every offline command that confirms the deployment takes the same UUID.
  Each installation, including a reinstall from scratch, gets a new UUID; a
  restore reuses the UUID of the deployment it restores.
- A fixed Compose project name for this deployment.

### Google sign-in project

The Admin portal signs people in with Google through the OAuth client above.
That client lives in a Google Cloud project, and the project's **Google Auth
Platform** pages (Branding, Audience, Data Access) decide who may sign in and
what Google shows them. Google changes these rules from time to time; each
statement below cites the Google page it was checked against on November 1,
2026, so check that page again before relying on it.

- **Audience: External.** An *Internal* project admits only accounts of the
  project's own Google Workspace organization, so a Ministry leader signing in
  with a Gmail, AT&T or BellSouth address is refused. Stewardship needs
  *External*, which admits any Google account; the Users page still decides
  who gets in. (Google:
  [Manage App Audience](https://support.google.com/cloud/answer/15549945).)
- **Publishing status.** A *Testing* project normally admits only the people
  listed under Audience → Test users (at most 100), shows each of them a
  warning first, and makes their consent expire after seven days. Basic
  sign-in is exempt. Google's page says: "The only exception to this behavior
  is if your app requests a subset of the following: name, email address, and
  user profile (through the userinfo.email, userinfo.profile, openid scopes or
  their OpenID Connect equivalents). For such requests, your users do not
  need to be in the trusted user list, they will not see a warning message,
  and their authorizations will not expire after 7 days." Stewardship asks for
  `openid` and `email` only, so today a Testing project neither blocks nor
  warns anyone. The test-user list, the 100-user limit, the warning and the
  seven-day expiry would apply only if the project asked for any other
  scope. Add test users with **Add users** on the Audience page. Select **Publish app** to
  move to *In production*, which admits any Google account (same page as
  above).
- **App name.** On the Branding page, set the app name to exactly
  `ParishKit Stewardship`. The Privacy policy's Limited Use statement names
  the app that way, and Google compares that statement with the consent
  screen's app name.
- **Pages Google requires.** An external app in production must list an
  application home page, a privacy policy and terms of service on the Branding
  page, on an authorized domain (the parish's top private domain, verified in
  Google Search Console), and the home page "can not be only a login page"
  and must link the privacy policy. Stewardship's public pages are those:
  `<public origin>/about/` (home page), `<public origin>/privacy/` and
  `<public origin>/terms/`; every page's footer links them (see
  [public information pages](../specs/stewardship/architecture/spec.md#public-information-pages)).
  Have the parish approve their wording first. Google's pages differ on the
  terms of service: the Branding help says the three links "are required for
  all external production apps", while the brand verification page calls the
  terms of service "optional"; Stewardship provides all three either way.
  (Google:
  [Manage OAuth App Branding](https://support.google.com/cloud/answer/10311615);
  [brand verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/brand-verification).)
- **When Google must verify the app.**
  - Basic sign-in (`openid`, `email`, and `profile`, which Google pre-fills as
    non-sensitive scopes) needs no scope verification. Stewardship asks for
    `openid` and `email` only. (Google:
    [sensitive scope verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification).)
  - **Brand verification** is needed before the consent screen shows the
    app's name or logo for an external app; it typically takes two to three
    business days. (Google: brand verification, above.)
  - **Sensitive scopes**, which Stewardship does not ask for (the Data
    Access page lists each scope as non-sensitive, sensitive or restricted:
    confirm it there), need Google's review, which can take up to ten days and
    needs a demonstration video. (Google: sensitive scope verification,
    above.) Restricted scopes need a further review, and an annual security
    assessment only when the app stores or sends restricted-scope data
    through its own servers. (Google:
    [restricted scope verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification).)
  - Until a sensitive scope is verified, a published app shows the "unverified
    app" screen and is limited to 100 new users in total. (Google:
    [Unverified apps](https://support.google.com/cloud/answer/7454865).)
- **Keep Production's project to basic scopes.** On the Production project's
  Data Access page, list only `openid` and `email`. Stewardship needs no
  more: sign-in through another verified address, which needed the
  sensitive `user.emails.read` scope, was dropped
  ([#2387](https://github.com/epiphany40223/parishkit/issues/2387)). A
  person whose Google account uses an address the parish doesn't know gets
  that address added to their ParishSoft Member record instead
  ([leader sign-in guide](stewardship-leader-sign-in.md#a-google-account-with-another-address)).
- **A separate project for experiments.** Try new scopes in a second Cloud
  project (External, Testing, with yourself as a test user), never in
  Production's project.

#### The "Google hasn't verified this app" page

With Stewardship's basic scopes (`openid` and `email`) Google does not show
this page, in Testing or in production (see **Publishing status** above).
Google shows it only to an app that asks for a scope beyond basic sign-in
while the project is in Testing, or while a published app's sensitive scope
is not yet verified. Stewardship asks for no such scope
([#2387](https://github.com/epiphany40223/parishkit/issues/2387)), so
leaders' sign-in emails need no warning about it.

## Commands and generated paths

The runbooks write Compose commands as `docker compose ... ARGS`, where
`...` is the deployment's one rendered Compose file and its fixed project
name:

```text
docker compose -f RUNTIME_ROOT/config/services/compose.json -p PROJECT ARGS
```

- **Work in a root shell** (`sudo -i`). The runtime root is closed to every
  login but root's and the application's, also to one that may use Docker.
- **`PROJECT`** is `parishkit-stewardship` on a site that the installer made,
  and usually `stewardship` on one set up by hand.
- **`COMPOSE_FILE`**, in some commands, is that one Compose file.
- **To see both:** `docker compose ls --all` lists each project with its file,
  as long as its containers exist, stopped ones too. Without them, look in the
  operators' notes, or after `-p` and `-f` in the backup lines that
  `grep -rn backup-worker /etc/cron.d` shows (on another server, in the old
  one's backup of `/etc`).
- **The scripts take `stewardship`** unless they are told another name. The
  ones that run over ssh read `STEWARDSHIP_PROJECT`, `pk-inspect` reads
  `PK_INSPECT_PROJECT` and `pk-admin` `PK_ADMIN_PROJECT`; `pk-restore` has
  `--project`.
- **Never put `sudo` after a setting.** In `NAME=VALUE docker compose ...`, a
  `sudo` before `docker` normally drops the setting without a word, and the
  command runs without it. In a root shell none is needed.

Use `compose.json` from the first command on, before the setup wizard and
after it, with Slack or without; always exactly one file, never an overlay.
`provision-runtime` and every upgrade also write `compose-initial.json`,
which is the same, and `compose-slack.json`, which differs only in the name
of the worker's settings file, whose content is the same too. They are there
for deployments that already use them: one whose containers or cron lines
name another of the three keeps working, and needs no change. Where its
containers run under another one (`docker compose ls --all` names it), go on
using that one in these commands.

`provision-runtime` also writes the per-service configuration each command's
`--config` names as `RUNTIME_ROOT/config/services/SERVICE.yaml`:
`WEB_CONFIG` is `web.yaml`, `PROVISION_CONFIG` is `database-provision.yaml`,
`BOOTSTRAP_CONFIG` is `bootstrap.yaml`, and a smoke check's `SERVICE_CONFIG`
is the configuration of the service it runs in. `docker compose ... config` shows the exact
paths and the three credential installer services that run (named
`credential-installer-TARGET`; with `--profile '*'` also the
[nine that do not](stewardship-credential-installers.md#which-installers-run)).
Provisioning also creates the empty
credential directories; the Google OAuth client goes in
`RUNTIME_ROOT/credentials/google_oauth/credential` and the backup public key
in `RUNTIME_ROOT/credentials/backup_data/credential` (both `10001:10001`,
mode `0600`), unless the deployment YAML overrides those paths. The backup
public key is the file `stewardship-backup.pub` exactly as `openssl` wrote
it on the parish's own computer, checked with the image's
`backup-key-check` before it is installed (backup runbook,
[Installing the public key](stewardship-backup-runbook.md#installing-the-public-key)).

The offline commands `provision-runtime`, `collect-static` and
`retarget-image` run in the application image with no network and nothing
writable but what they need. For `provision-runtime` and `retarget-image`,
the runtime root is mounted read-write at its own path and the deployment
YAML read-only:

```text
docker run --rm --init --network none --user 10001:10001 --read-only \
  --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,mode=1777 \
  --mount type=bind,source=RUNTIME_ROOT,target=RUNTIME_ROOT \
  --mount type=bind,source=/path/to/deployment.yaml,target=/run/operator.yaml,readonly \
  IMAGE provision-runtime --config /run/operator.yaml --image IMAGE
```

The image's entry point is `pk-stewardship`, so the subcommand follows the
image. `retarget-image` uses the same line with
`retarget-image --config /run/operator.yaml --image NEW_DIGEST`, run in the
new image. `collect-static` needs no YAML; mount only the empty static
directory read-write:

```text
docker run --rm --init --network none --user 10001:10001 --read-only \
  --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,mode=1777 \
  --mount type=bind,source=RUNTIME_ROOT/cache/static,target=RUNTIME_ROOT/cache/static \
  IMAGE collect-static --destination RUNTIME_ROOT/cache/static
```

A store or credential path that the deployment YAML overrides to a place
outside the runtime root needs its own read-write bind mount at the same
path. When the runtime root lives in a Docker named volume instead of a host
directory, mount that volume in place of the runtime root's bind mount
(`--mount type=volume,source=VOLUME,target=` a parent of the configured
root, in both forms) and add `--bind-source-root DAEMON_RUNTIME_ROOT` to
`provision-runtime`, as
[Initial preparation](stewardship-runtime.md#initial-preparation) says.

## First installation

A new installer does all of this with one command, on a new server with Ubuntu
24.04: see [Installing Stewardship with the installer](stewardship-install.md).
It is new, and nobody has used it on a parish's server yet. The steps below are
the installation by hand.

Run the steps of the [runtime guide](stewardship-runtime.md) in this order.
Each step is idempotent in the sense the guide describes: a repeated command
either resumes with the same inputs or refuses; none deletes or adopts data.

1. Create the empty runtime root, owned by UID/GID `10001:10001`, and follow
   [Storage and identities](stewardship-runtime.md#storage-and-identities).
2. Run `provision-runtime` with the deployment YAML and the release digest, as
   [Initial preparation](stewardship-runtime.md#initial-preparation)
   specifies. It renders `config/services/compose.json`, and the two
   [other forms](#commands-and-generated-paths) of it, under the runtime root
   together with every per-service configuration; those rendered files are the
   only production Compose files. Then run `collect-static` into the empty
   static destination and install the Google OAuth client document at its
   credential path.
3. Follow the numbered steps of
   [First database and application startup](stewardship-runtime.md#first-database-and-application-startup)
   with `compose.json` and a fixed project name: dependencies,
   `database-roles` (which also installs the
   [text search extension](#text-search-extension-765)), bootstrap
   `prepare`, `migration`, `database-grants`, bootstrap `import`, then the
   online services. Start `caddy` last, once the
   DNS record resolves; it publishes 80 and 443 and obtains the certificate.
4. Check the deployment with `pk-stewardship health --config WEB_CONFIG`
   inside the web container, as
   [Health, credentials and incidents](stewardship-runtime.md#health-credentials-and-incidents)
   describes, and open `/admin/login` on the public origin: it must serve
   the sign-in page over HTTPS. The origin must deny `/health/` and
   `/metrics`. Before setup, `/` answers 503 "not configured yet". The
   scheduler's log then says once that it waits for setup (`startup_waiting`,
   reason `initial_setup`; again after a restart) and once that it goes on
   (`startup_wait_ended`, reason `setup_completed`). Two other services do log ERROR lines in this
   time with nothing wrong: `web` one `unstructured_log_suppressed` for each
   page it answers with 503, and the configuration installer a few
   `configuration_unavailable`, while setup finishes, until each new
   credential is installed and acknowledged.
5. Sign in as the initial Administrator and run the setup wizard, entering
   the ParishSoft, mail-provider and optional Slack credentials. Nothing
   needs doing on the server: `worker` and `mail-dispatch` pick up and
   acknowledge each installed credential themselves, then restart once on
   their own after setup completes, as the runtime guide's
   [setup section](stewardship-runtime.md#first-database-and-application-startup)
   says. Only if Finishing setup says a key is taking longer than expected,
   follow that section's fallback (recreate the two services and acknowledge
   each request inside them, as the
   [credential installer guide](stewardship-credential-installers.md) says).
   The wizard finishes by importing the parish's data; the deployment stays
   in Testing mode with a draft campaign and sends no Family mail.

Record the complete release image reference
(`ghcr.io/<owner>/<repository>/stewardship@sha256:<64 hex>`, never only a
version tag), the deployment UUID, the project name and the runtime root in
the operators' notes: an upgrade and a restore both need them, and a
restore onto a new host pulls the image by that reference.
Keep those notes, and the deployment YAML, off the host with the backup's
private key, as the
[backup runbook](stewardship-backup-runbook.md#the-key) says: a restore onto
a new host starts from them, and no backup set holds them.

## Validation in Testing mode

The deployment is safe to explore in Testing mode: Testing-routed mail goes
only to the one configured Testing recipient (a staff address, set in the
setup wizard) and no Production Family code or link is live. Before the pre-launch
gate, the human runs the [smoke checks](stewardship-smoke-tools.md) inside the
deployed containers (ParishSoft read, Google Workspace mailbox with one test
message, optional Slack, and the Google OAuth client followed by a real
sign-in), staff validate the Family form, content, templates, schedules and
reports, and the load check of the launch scope's reduced item 7 runs here.
Bugs found now are fixed by ordinary pull requests and reach the host through
the [upgrade](#upgrade) below, except a release that adds a SQL login, a
runtime path or a table to the fresh-install baseline: retarget and migration
cannot create those in an existing deployment, so before the schema freeze the
validation deployment is reinstalled from scratch to pick such a release up.
The v1 backup release is one of them: a deployment provisioned before it has
no backup login, password, directory or record table, and must be reinstalled.

### Staff validation checklist

**The Family form.** In Testing the portal opens at any time before the draft
campaign's end, weeks before its start too, once the scheduler has made the
campaign's Testing rehearsal (within a few minutes when the parish data from
ParishSoft is up to date). A Family signs in with its real code or link, the
same ones that work after go-live; Staff see each code in the Campaign Family
directory, and **Open form** there opens a Testing session. To test chosen
Families by email without mailing the whole parish:

1. Leave the draft campaign's dates and mail schedules as they are. Only to
   see the scheduled daily and weekly Admin reports as well (step 4), set
   the start date to today (not earlier: a past
   start makes the scheduler produce catch-up daily reports for the days in
   between) and leave the initial invitation and reminders at their real
   dates, so no scheduled invitation is due yet. Those reports, like every
   scheduled email, wait for the start.
2. On the campaign's content page, open the Family email's test page and
   choose **Choose Families to try**, in its **Send yourself a test**
   panel. Add up to ten Families with **Add a Family** (by name, envelope
   number, street or Family DUID); each shows Ready once checked. Then
   choose **Send 3 test emails** (the button counts the
   Families). If the page says the site is still getting the campaign
   ready, wait a few minutes; if it says the Family links are not made yet,
   run a full ParishSoft refresh.
   At most ten such tests are in progress per campaign.
3. Each chosen Family's real message arrives at the Testing recipient's inbox (subject
   `[TEST]`, a banner naming the intended Family) with that Family's
   real code and link. Sign in by
   the link, or by the code on the portal's home page `/`, choose **Continue
   with test**, fill in the form, tick the acknowledgment and choose
   **Submit test response**. A Testing receipt then arrives at the Testing
   mailbox. Test answers never count, never appear in reports and are
   deleted at activation.
4. Check the daily and weekly Admin reports and a manual weekly report at the
   Testing recipient's inbox (they show zero participation: they count only live
   answers), the reports and exports pages (which exclude Testing answers by
   design), and the Go live page's Testing responses list.
5. Before going live, move the start date back to its real date if you
   changed it, send one chosen-Family test again (any configuration change
   voids the earlier ones as readiness evidence), and wait until every Testing
   message has finished (delivered, failed or cancelled): readiness requires it, and
   cleanup at activation deletes all Testing data. A Testing message whose
   outcome is unknown does not finish by waiting; an Administrator resolves
   it as the launch runbooks'
   [unknown-delivery procedure](stewardship-launch-runbooks.md#messages-in-delivery_unknown)
   describes.

Moving the invitation itself into the validation window instead would send a
Testing invitation for every Family with a deliverable email address to the
one Testing recipient's inbox; the chosen-Family send makes that unnecessary. The
[chosen-Family test guide](stewardship-family-test-send.md) records the
design.

**Browsers.** On a phone and on a desktop browser, check the Family portal's
code entry, link sign-in, every form step, the review and submit, and
sign-out, and the main staff pages: home, campaign and schedules,
reports and exports, deliveries, and background work.

**Load.** The launch scope's single load check at the parish's real Family
count runs against this deployment, inside its web container, while the
Testing Family portal is open (the draft campaign's end has not passed and its
rehearsal has started, as for the Family-form test above):

```text
docker compose ... exec -T web pk-stewardship load-check --config WEB_CONFIG > load-check.json
```

It only reads, in read-only transactions with statement and lock time
limits. It times loading the Family form's source inputs for a sample of
eligible Families (`--samples`, default 200: half the largest households,
half spread across the rest), serially and with a few concurrent readers
(`--concurrency`, default 4, never more than the web service's threads or
the web database login's spare connections), and the first pages of the
statistics, financial and information reports, 20 times each, one at a
time. It sends no mail, signs no one in, writes nothing, never touches Valkey
and prints only counts and seconds. The verdict compares each p95 with the
architecture specification's targets: 2 seconds for the Family form's inputs
and the statistics page, 3 seconds for a report's first page. The form timing
covers the per-Family source read, not the whole page, so it is a lower bound
for opening the form. A phase stops after five failed reads, and the whole
check after 15 minutes; anything not reached counts as not run and fails
the check. A Family that stops being eligible during the check is skipped,
but a phase that measures fewer than half its samples fails.

- Exit `0`, `"result": "pass"`: passed; keep the JSON with the gate evidence.
- Exit `1`, `"result": "fail"`: a target was missed or reads failed; report
  it as a launch blocker.
- Exit `2`: it did not produce a verdict, and the one-line error says why.
  It was refused (invalid options, no portal-eligible Families, no spare web
  database connections, offline work in progress, or otherwise not the web
  container of an open Testing campaign with promoted data); the Testing
  portal closed, the campaign became unavailable or the parish data was
  refreshed during the check (run it again); or an unexpected error stopped
  it (see the process log).

If a Testing invitation run exists for the current rehearsal, the
output also times it under `invitation_run`, for information only. Run the
check outside an upgrade. The [load check guide](stewardship-load-check.md)
records its design.

**ParishSoft values the form refuses.** One malformed Member value in
ParishSoft (a name or other field over its length limit, a tab or line break,
an over-long email or phone) stops that whole Family's form from loading. (A
date that can't be read stops the whole refresh instead.) Before launch, and
after a large ParishSoft cleanup, list every such value for the current
campaign's portal-eligible Families:

```text
docker compose ... exec -T web pk-stewardship source-form-check --config WEB_CONFIG > source-form-check.json
```

Like the load check it runs in the web container under the web database
login, only reads, and needs a current campaign and promoted parish data,
but not an open portal. It prints the Family DUID, Member DUID, field name
and kind of each refusal, never the value. Kind `value` is a field value to
fix; kind `record` is a Member record (field `member`) or a Member's contact
record that cannot be read at all. Exit `0` (`"result": "clean"`) means
none; exit `1` (`"result": "findings"`) means fix each listed field in
ParishSoft, refresh the parish data and run it again; exit `2` means it was
refused or failed, and the one-line error says which.

It checks Member and contact values only. A clean result does not rule out
a form refused for Ministry or financial source data, or for the snapshot
itself.

**Not testable before activation.** Delivery pause and resume exist only for
the Production campaign.

### Reinstalling the validation deployment

Provisioning needs a new, empty runtime root and never adopts existing data,
so a reinstall builds a second deployment beside the old one rather than
resetting it. Nothing in it deletes data. (To retire a site after its
campaign, follow [Taking down a site](stewardship-take-down.md) instead.)

1. Disable the old deployment's backup and off-host copy cron jobs and wait
   for any run already in progress to finish (`docker ps` shows no
   `backup-worker` container). Then take the old deployment down with
   `down` (never `down -v`) on its Compose file and project name. That
   removes its containers and networks and frees ports 80 and 443 and the
   fixed subnets of its internal `backend` and `proxy` networks
   (`172.29.240.0/24` and `172.29.241.0/24` unless the deployment YAML's
   `runtime_network` sets others), which a second project could not
   otherwise create.
   Every byte of its data lives in bind mounts under its runtime root, and
   `down` leaves those untouched.
2. Leave the old runtime root, database files and credentials where they
   are: its rendered files hold absolute paths under that root, so it can be
   started or restored again only at that path. Never delete its markers to
   make it look empty.
3. Install the new deployment from [First installation](#first-installation)
   into a different, empty runtime root, with a new deployment UUID and a
   different project name. Its `caddy` obtains a new certificate on first
   start; Let's Encrypt allows a handful of certificates for one name per
   week, so avoid reinstalling repeatedly in a short span. Then set up
   backups for it as the
   [backup runbook](stewardship-backup-runbook.md#the-key) says: install the
   same public key as its `backup_data` credential, point the cron jobs at
   its Compose file, project name and `backups/` directory, and run the first
   backup, which upgrades and grants require within 24 hours.
4. Deleting the old runtime root or database is a separate decision for
   the human, never part of the reinstall. The launch scope
   forbids deleting the validation deployment's database without explicit
   authorization.

## Pre-launch fast deploys

Before launch, while the validation deployment holds only disposable data,
[`tools/stewardship-dev-deploy.sh`](../../tools/stewardship-dev-deploy.sh)
moves it onto the current checkout in a few minutes, without CI or a release.
It sends the tracked files (including uncommitted edits) to the host, builds
the image there, pushes it to GHCR to obtain the digest production admits,
and then follows this runbook's [upgrade](#upgrade) steps: the upgrade
check and a fresh static tree prepared while the site still serves, the
background services stopped, a best-effort backup, then `web` stopped,
`retarget-image`, migration and grants (skipped when the upgrade check
answers `t`), the static tree swapped in, `web` started and then the rest,
and health. The host must be logged in to GHCR with a token that can write
packages (`docker login ghcr.io`).

Only the steps between stopping `web` and `web` turning healthy again are
downtime, and the script reports that span. Before #162 that span was 65–80
seconds: about 6 for stopping, 3–4 for `retarget-image`, 12 for migration
and grants, 3 for static collection and 50 for starting every service at
once and checking health. Without a schema or grant change it should now be
about 15–20 seconds (stopping `web`, `retarget-image`, the no-op query and
`web`'s own start), and about 12 seconds more when migration and grants run.

It chooses the Compose file from the database's setup completion marker, not
from whatever happens to be running: `compose.json` once setup has completed
(or `compose-slack.json`, which renders the same mounts, if the project
already runs under it), otherwise `compose-initial.json`. It then starts every
online service of that file, so a run also repairs a deployment that an
interrupted deploy left partly stopped. It finishes by checking that each
online service is running and healthy, naming any that is not, and prints a
timestamp for every step plus how long `web` was down. If the
database itself is not running, it refuses before stopping anything and says
how to start it. Run it from the checkout:

```sh
STEWARDSHIP_HOST=HOST STEWARDSHIP_UUID=UUID STEWARDSHIP_PROJECT=PROJECT \
tools/stewardship-dev-deploy.sh
```

Its `retarget-image` renders the documents with the default
[bulk send batch](stewardship-family-mail-dispatch.md#the-bulk-family-send-and-its-batch-size).
Its `STEWARDSHIP_BULK_FAMILY_SEND` setting was removed with the bulk switch
in #2520.

Its images skip CI, so they are never deployed to a campaign serving real
Families: go-live runs a digest from a real release. The script enforces
this on the host: before it builds, pushes or stops anything, it refuses
once the deployment's campaign has been activated to Production (a
`stewardship_production_request` row has `activated_at` set), and it also
refuses when it cannot read that answer. From then on, deploy only a
release digest through [upgrade](#upgrade), normally with the
[scripted upgrade](#scripted-upgrade), which the refusal names. It also
refuses beside an update ([On a server with the
updater](#on-a-server-with-the-updater)).

By default it also starts the services with debug logging
(`PARISHKIT_DEBUG_LOGGING=1`, which the generated Compose files pass to every
application service): log lines then keep the original message, logger and
traceback that normal logging drops, and DEBUG records appear. Those can hold
personal data and secrets (personal-link tokens and other secret URL values
are still [redacted](../specs/stewardship/operations/spec.md#production-ingress-and-tls)),
so use it only while the data is disposable;
`STEWARDSHIP_DEBUG_LOGGING=0` turns it off. Running `docker compose up` by hand
without the variable recreates services with debug logging off. Should a web
service still have debug logging on once the deployment is in Production,
every Admin page shows a "Debug logging is on in Production" notice; step 1
of the launch runbooks'
[Production activation](stewardship-launch-runbooks.md#production-activation)
checks every container before activation. An Administrator can also turn it
off at once from System health, without recreating anything; see
[turn off debug logging](#turn-off-debug-logging-530).

## Production activation

Activation is an Administrator's workflow in the portal, bracketed by the
operator's backups; the step-by-step procedure, including withdrawal, is the
launch runbooks'
[Production activation](stewardship-launch-runbooks.md#production-activation).
Activation is scheduled for October 1, 2026 in the launch scope's
[schedule](../plans/stewardship/v1-launch.md#schedule).

## Upgrade

An upgrade moves the deployment from the recorded release digest to a newer
one. Until the pre-launch gate freezes the schema, the validation deployment
may instead be reinstalled from scratch when a baseline change lands, as the
launch scope's
[production-readiness activation](../plans/stewardship/v1-launch.md#production-readiness-activation-and-schema-freeze)
allows; after the freeze, every schema change is a forward migration and this
procedure is the only way forward. It applies the operations specification's
[production upgrade](../specs/stewardship/operations/spec.md#production-upgrades)
sequence with the commands that exist.

A site that runs a release before 1.50.0 and has its Family form open (in
Testing or through Staff's Open form too) must first upgrade to 1.56.0 and run
it for four hours, the longest a Family session lasts, because a tab opened
under the older release can't draw the form of a release with
[#3285](https://github.com/epiphany40223/parishkit/issues/3285).

1. **Check and prepare the release, stop the background services, then back
   up.** Read the release notes first: a release that narrows a runtime
   grant cannot be taken by this procedure (see step 4). While the site is
   still up, do everything that needs only the new image, so none of it adds
   to the time `web` is down:
   - Verify its build provenance, unless `release.sh` printed this digest
     (it has already verified it):
     `gh attestation verify oci://NEW_DIGEST --repo OWNER/REPOSITORY --signer-workflow OWNER/REPOSITORY/.github/workflows/release.yml --source-ref refs/tags/stewardship-vX.Y.Z --deny-self-hosted-runners`
     (`refs/tags/vX.Y.Z` for a release up to 1.23.0),
     from any machine with `gh` signed in. Stop if it fails: the image was
     not built by this repository's release workflow for that tag. The
     [release image guide](stewardship-release-image.md#the-pushed-digest-is-smoke-tested-and-attested)
     says what it checks.
   - Pull it: `docker pull NEW_DIGEST`. The package is public (since
     2026-11-29), so no registry login is needed.
   - Compare the PostgreSQL, Valkey and Caddy images it pins with what runs,
     and pull any that differ: [Service images](#service-images-3126). Stop
     if PostgreSQL's major version would change.
   - Collect its static files: create an empty `cache/static.next` owned by
     `10001:10001` with mode `0700` and run `collect-static` into it in the
     new image, exactly as first installation does. Nothing serves that
     directory until step 5.
   - Render its upgrade check: in the new image, with the same isolation as
     step 3 but the runtime root mounted read-only, run
     `pk-stewardship upgrade-check --config /run/operator.yaml --confirm-deployment UUID`
     and save its output as `upgrade-check.sql`. It opens no database; it
     prints the read-only query step 4 runs. You can also run that query now,
     exactly as step 4 does, as an advisory preflight: `f` tells you step 4
     will run migration and grants. A sentence saying the inspection login
     owns objects means
     [clean them up](#clean-up-when-the-inspection-login-owns-objects)
     first; the scripted upgrade refuses it here. If the command itself says
     `deployment YAML changed`, stop: step 3 would refuse it with the site
     down. Do as
     [Changing the YAML](../development/stewardship-deployment.md#changing-the-yaml-of-an-installed-site)
     says. For a release whose notes promise no
     schema or grant change, or one that narrows a grant, `f` is the cue to
     stop and investigate before anything stops. Only step 4's answer
     decides anything.

   Then stop the background services: `worker`, `scheduler`,
   `mail-dispatch`, `config-installer` and every credential installer that
   runs, with `stop` on the current Compose file and project name. `web` keeps serving
   while they drain, which can take up to their stop grace period (360
   seconds by default) when the worker is finishing a task. While they are
   stopped, background work waits:
   - outgoing mail (Family confirmations and receipts, personal-link and
     setup mail) and Slack alerts queue until step 6;
   - configuration and credential requests an Admin submits wait for their
     installers. Time-limited ones can expire meanwhile: an integration
     setup intent lasts an hour, and a fresh re-authentication five
     minutes.

   Keep the gap short, and tell Admins not to start credential changes
   during the upgrade.

   Then run the backup (`run --rm backup-worker`, as the
   [backup runbook](stewardship-backup-runbook.md#the-nightly-backup) says;
   it runs beside `web` under the shared interlock) and confirm its off-host
   copy. Taking it now, after the drain and just before `web` stops, keeps
   small what a database-restore rollback loses: everything that `web`
   accepted after the backup began. While the site is still down, that is what
   Families submitted during the backup (about half a minute on the validation
   host) and its off-site copy, until step 2. The copy is usually short. The
   updater allows it and the backup 45 minutes together; a run by hand can wait
   for hours on a bad connection. Once the new release has served, everything
   since then is lost too. `pk-restore` saves
   [a list of those answers](stewardship-answers-after-backup.md); before a
   restore by hand, make it yourself. Do not continue
   without the backup: it is the only rollback. When step 4 runs migration and
   grants, they refuse a configured deployment whose newest recorded backup is
   more than 24 hours old. When step 4's check lets them be skipped, nothing
   checks the backup's age, so confirm yourself that this backup completed.
2. **Stop `web`** with `stop` on the same Compose file and project name. The
   site is down from this moment. If a background service was restarted
   since step 1, stop it again too: every online service must be stopped
   before step 3. Leave `postgres` and `valkey` running, and leave `caddy`
   running too: it holds no startup interlock, and while `web` is down it
   answers every request with its own self-contained "We're updating the
   site" page (HTTP 503 with `Retry-After`) instead of a refused
   connection. A `caddy` from a release before that change still holds the
   interlock and makes every offline step refuse, so stop it too on the
   first upgrade to this release. Stopping, not restarting, matters (here
   and in step 1): online services use
   `unless-stopped`, so a crashed service would otherwise come back during
   the offline work, as
   [Offline work and upgrade boundary](stewardship-runtime.md#offline-work-and-upgrade-boundary)
   warns.
3. **Retarget the image.** In the *new* application image, with the same
   isolation as provisioning (UID/GID `10001:10001`, no network, read-only
   root, the runtime root read-write and the deployment YAML read-only), run
   `pk-stewardship retarget-image --config /run/operator.yaml --image NEW_DIGEST`.
   It re-renders every generated document (the three Compose files, the
   per-service configurations and the Caddyfile) from the recorded inputs
   with the new digest, rewrites those that differ and updates the
   provisioning record; it runs in the new image so that the new release
   renders the documents it will run under. It refuses a changed deployment
   YAML and a still-running online service with nothing written; passwords
   are never regenerated, and a password, login or directory the new release
   needs but the deployment never had is a refusal (see the Testing-mode
   section above). If the command was interrupted, run it again with
   the same digest. Details:
   [release image guide](stewardship-release-image.md#retargeting-re-renders-the-generated-documents).
   When step 1 found another PostgreSQL or Valkey image, recreate that
   service now, as [Service images](#service-images-3126) says: nothing in
   the later steps does.
4. **Migrate.** First run step 1's query as the database superuser, in a
   read-only session, now that nothing online can change the answer:
   `docker compose -f COMPOSE_FILE -p PROJECT exec -T -e PGOPTIONS='-c default_transaction_read_only=on' postgres psql -U pk_stewardship_operator -d DATABASE -At -v ON_ERROR_STOP=1 < upgrade-check.sql`,
   where `DATABASE` is the deployment's configured database name (the
   query itself also refuses any other database).
   It prints `t` only when both commands below would change nothing: the
   applied migrations are exactly the new image's, the download capacity is
   the budgeted one, and every foundation login already has exactly the
   attributes, connection limit and grants that the new image's
   `database-grants` requires, installs and admits, with this release's
   operational log writer guard in place. Then skip both commands; every
   service still verifies the schema and its own grants when it starts. On
   anything else, including an error, first install the
   [text search extension](#text-search-extension-765) as the database
   superuser (it changes nothing when already installed), then run
   `run --rm database-provision database-grants --limits-only --config PROVISION_CONFIG --confirm-deployment UUID`,
   which sets every login's [connection limit](#connection-limits-2333)
   (the migration login checks its own when it starts, and with the limits
   already right it changes nothing), and then both:
   `run --rm migration`, which applies forward migrations with the schema
   owner, and `run --rm database-provision database-grants --config PROVISION_CONFIG --confirm-deployment UUID`,
   which installs new runtime grants. On a deployment that has completed
   first installation both commands admit the change only when a backup
   completed within the last 24 hours is recorded (step 1); otherwise each
   refuses with the generic offline-refusal error and exit status 2, and the
   process log carries a `startup_rejected` line whose `failure_kind` is
   `upgrade_backup_required`. Run steps 1 to 4 in one sitting: once step 3
   has run, the backup profile runs the new image, which refuses a schema
   with migrations still to apply, so a step 1 backup that has aged cannot
   simply be taken again. When either command refuses for a missing
   backup, keep the online services stopped. If the release changes no
   schema, or `migration` already succeeded, the schema matches the new
   image: take the backup (`run --rm backup-worker`), confirm its off-host
   copy and repeat this step. Otherwise run `retarget-image` back to the
   previous digest in that previous image, take the backup and confirm its
   off-host copy, then run `retarget-image` with the new digest again in
   the new image, as step 3 does, and repeat this step. If the previous
   image's `retarget-image` refuses, first confirm the previous digest
   against the operators' notes and that every online service is stopped,
   since its error names no cause. The database is still untouched,
   because the migration refused before applying anything; the likely
   cause is a deployment field the previous release does not know, in
   the deployment YAML or in the provisioning record step 3 rewrote.
   Remove any such field from the deployment YAML (step 3 admitted only
   inputs equal to the recorded ones, so it can hold only its default).
   Then open the step 1 set's files as the backup runbook's
   [Restore for real](stewardship-backup-runbook.md#restore-for-real) steps
   2 and 4 describe (confirm the set against its recorded manifest digest,
   open `files.tar.sealed` with `backup-open` where the private key is
   kept, bring the result to the host privately and extract it into an
   empty private staging directory), move the current
   `.stewardship-provisioned.json` aside under a new name (never delete
   it), put the set's record in its place, owned by `10001:10001` with
   mode `0600`, and run the previous image's `retarget-image` again; then
   securely delete the decrypted `files.tar` and the staging directory on
   the host and on the key machine, as that procedure's step 10 does, and
   continue as above. Restore nothing else from the set: the online
   services changed the database and the other trees after it was taken.
   Only if that retarget still refuses, follow the database-restore
   [rollback](#rollback) from the step 1 backup, which loses whatever the
   online services wrote between the step 1 backup and step 2 and needs
   the full restore procedure, including its comparison with the mail
   provider's logs. The
   [gate round 5 ledger](stewardship-gate-round5-fixes-reviews.md) records
   how this recovery was checked. A release that changes neither the
   schema nor a grant makes the query print `t`, so both commands are
   skipped. `database-grants` never revokes: for a release that
   *narrows* a runtime grant on a table that still exists, it refuses the
   whole run, because a login already holds a privilege the new release no
   longer lists, and the new release's services would refuse that excess
   privilege anyway. Reading the release notes in step 1 (and step 1's
   advisory run of the query, which answers `f` for such a release)
   catches it before `web` stops: before the schema freeze it
   is taken by reinstalling, and after it the release must bring its own
   revocation step. `migration` runs first and commits, so if
   `database-grants` refuses after a successful migration, start neither
   image: recover with the database-restore [rollback](#rollback) (or,
   before the freeze, by reinstalling). For the release whose notes announce
   the users upgrade, run this step as [Users upgrade](#users-upgrade-952)
   says.
5. **Refresh the static files.** `caddy` serves the packaged JavaScript and
   stylesheets from `cache/static`, which `collect-static` fills once and
   never overwrites, so a release that changes or adds a static file would
   otherwise ship its templates with the previous release's scripts. Step 1
   collected the new tree into `cache/static.next`. Copy the current
   `cache/static` aside under the name
   of the release being replaced (for example
   `cache/static.PREVIOUS_DIGEST`, never deleting it), then refresh
   `cache/static` *in place*: empty it and copy `cache/static.next`'s
   contents into it. Do not move or replace the `cache/static` directory
   itself: the running `caddy` has it bind-mounted, and a directory moved
   aside stays mounted in its place. Never skip emptying it: `caddy` sends
   a file's `.gz` copy to every browser that accepts gzip (#3095), so a
   leftover `.gz` from another release would be served in place of the new
   file. Keep the old tree until the release is accepted. A rollback does
   not use it, but collects the previous release's files again.
6. **Start and check.** Start `web` alone first with `up --detach --wait web`
   on the same Compose file (`compose.json`, or the one the deployment
   already runs under) and project name: every other online service imports
   the application and runs its health probes at the same time, so starting
   them together makes `web` take several times longer to turn healthy. Then
   `caddy`, then, once the site answers again, the remaining online services
   with `up --detach --wait`: those `config --services` lists. Then remove what
   the old release still ran and the new one keeps under a profile, such as
   [nine credential installers](stewardship-credential-installers.md#which-installers-run);
   the command leaves running containers alone. Never leave out the names:
   it would remove every stopped service.

   ```sh
   jq -r '.services | to_entries[] | select(.value.profiles) | .key' COMPOSE_FILE
   docker compose ... rm --force NAMES
   ```

   A service whose database is not ready yet
   waits for it for about 60 seconds before refusing, and holds the online
   startup lease while it waits, so stop every online service before
   offline work even when one is still starting (see
   [online service startup](../specs/stewardship/operations/spec.md#online-service-startup)).
   Caddy reads its
   Caddyfile only when it starts, so compare what the running `caddy`
   loaded (`exec -T caddy sha256sum /etc/caddy/Caddyfile`) with the host's
   `Caddyfile`; when they differ, use `up --detach --force-recreate caddy`,
   otherwise `up --detach caddy` leaves it alone. Comparing the loaded copy
   rather than a checksum taken before step 3 also catches a re-run after
   a failed upgrade. Until `web` is healthy again, `caddy` keeps serving its
   maintenance page, so a failed upgrade leaves that page up until the
   upgrade is re-run or rolled back. Run the health
   command and open `/admin/login` on the public origin (`/` answers 503 on
   a healthy site while the Family portal is closed or in a restore review).
   Confirm in the portal that background work resumed: the home page's
   latest refresh time advances and the background task pages show the
   scheduler running.
   `docker compose ... top worker` lists two application processes: the
   worker and its [source process](stewardship-runtime.md#the-workers-source-process)
   (`runtime ... --queue source`). A release that adds or removes that
   process changes no Compose service. The release that introduced it also
   raised the worker's SQL connection limit, which needs the one-time step
   in [worker connection limit](#worker-connection-limit-339).

   The new image recreates `mail-dispatch` and the scheduler, which returns
   them to batched Family mail; if the one-helper-per-message fallback is in
   use, put `PARISHKIT_STEWARDSHIP_FAMILY_MAIL_TRANSPORT=per_message` before
   this `up --detach` as well
   ([Falling back to one helper per message](stewardship-family-mail-dispatch.md#falling-back-to-one-helper-per-message)).
   Likewise it returns to two mail consumer processes; if the one-process
   fallback is in use, put `PARISHKIT_STEWARDSHIP_MAIL_CONSUMERS=1` before it
   too ([Falling back to one mail consumer](stewardship-family-mail-dispatch.md#falling-back-to-one-mail-consumer)).
   A `retarget-image` run without `PARISHKIT_STEWARDSHIP_BULK_SEND_BATCH`
   renders the default bulk send batch, 20; if the deployment uses another,
   run step 3 with it
   ([The bulk Family send and its batch size](stewardship-family-mail-dispatch.md#the-bulk-family-send-and-its-batch-size)).
   The bulk Family send itself has no switch since #2520, so a deployment
   that ran with it off moves to the bulk send here, and work the old
   release queued is finished by the new one with no cleanup.
   `docker compose ... top mail-dispatch` lists two application processes
   (`runtime ... --queue mail` is the second). The release that introduced
   them raised the mail login's SQL connection limit, which needs the
   one-time step in [mail dispatch connection limit](#mail-dispatch-connection-limit).

Record the new release's complete `IMAGE@sha256:DIGEST` reference in the
operators' notes, and keep the previous ones: a restore onto a new host
pulls the image a set was taken under by that reference. The old image
stays in the registry; nothing here deletes it.

### Scripted upgrade

[`tools/stewardship-upgrade.sh`](../../tools/stewardship-upgrade.sh) runs
steps 1–6 above one for one, over ssh from a checkout, on a deployment in
Testing or in Production (issue #460). The steps themselves are its host
half, [`tools/stewardship-upgrade-host.sh`](../../tools/stewardship-upgrade-host.sh),
which it uploads and runs on the host; the
[local laptop environment](stewardship-local-environment.md)'s `deploy`
runs the same file in its `local` mode, so a local deploy rehearses these
steps on a seeded local deployment. The manual steps remain the reference:
where the script and this runbook differ, the runbook is right; fix the
script. One step 1 check stays with you: the script does not verify the
image's build provenance, because its local mode deploys images no release
built; take the digest from `release.sh`, which verified it, or run step 1's
`gh attestation verify` first. On a server with the updater, use
[the updater](#on-a-server-with-the-updater) (`--now`) instead, which needs no
checkout. Run the script from the checkout with the release's
complete digest reference:

```sh
STEWARDSHIP_HOST=HOST STEWARDSHIP_UUID=UUID STEWARDSHIP_PROJECT=PROJECT \
STEWARDSHIP_IMAGE=IMAGE@sha256:DIGEST tools/stewardship-upgrade.sh
```

It reads its settings from the environment: `STEWARDSHIP_HOST`,
`STEWARDSHIP_UUID` and `STEWARDSHIP_IMAGE` are required;
`STEWARDSHIP_ROOT` (default `/opt/parishkit`), `STEWARDSHIP_PROJECT`
(`stewardship`, [not right for every site](#commands-and-generated-paths)),
`STEWARDSHIP_YAML`
(`/etc/parishkit/stewardship-deployment.yaml`) and
`STEWARDSHIP_IMAGE_REPO` (the official repository) override the
defaults; `STEWARDSHIP_SCHEMA_CHANGE=1` says the release notes announce a
schema or grant change. The script's header comment is the authoritative
list.

When the ssh user is not root, set `STEWARDSHIP_HOST_SUDO=1`: the script
then runs the host half as `sudo -n bash` (`sudo -n env NAME=VALUE … bash`
when it passes variables, such as the
[users upgrade](#users-upgrade-952)'s) and the image pruning after it as
`sudo -n bash`. `-n` refuses rather than asks for a password, since ssh's
standard input carries the script, so the operator's `sudo` must not
prompt for it; `env` after `sudo` keeps the variables that `sudo` would
otherwise drop. A private wrapper script that runs the host half under
its own `sudo` drops the `env` prefix, which the users upgrade needs: use
this setting instead. Check it before the window:

```sh
ssh HOST 'sudo -n env true && echo ok'   # must print ok
```

Before anything stops it refuses: an image reference that is not
`REPOSITORY@sha256:` with 64 lowercase hex digits (locally, before ssh); a
host without the Compose project; a Docker that does not answer which
services run or how (repeat the run once `docker ps` answers); a `worker`,
`scheduler` or `mail-dispatch` container, running or stopped, with a runtime
fallback (per-message transport or one mail consumer), which a recreate would
silently undo (recreate the service without the variable, or upgrade by hand
with it, [step 6](#upgrade)); a pulled image that does not carry the named
digest; and, unless `STEWARDSHIP_SCHEMA_CHANGE=1`, an advisory upgrade check
that answers anything but `t`, which is step 1's cue to read the release
notes. The 1.33.0 bulk send quick-stop
(`PARISHKIT_STEWARDSHIP_BULK_FAMILY_SEND` set in a container) is no longer
such a fallback: the upgrade recreates the services anyway, the new Compose
file passes no such variable, and no release since #2520 has the switch. The
script only notes that it was set and continues on the bulk send. To clear
the note first, recreate the services without the prefix.
From the off-site uploader's contract release on it also refuses a backup
profile with a route out, and on Production a host without the uploader's
cron line, a new enough Docker Engine and Compose or the one-shot networks'
`INPUT` drop (backup runbook,
[Upgrading to the contract release](stewardship-backup-runbook.md#upgrading-to-the-contract-release)).
It then stops the background services and takes the required backup; a
backup without a recorded off-host copy abandons the upgrade and restarts
those services. (Only for a site that is down already can a person go on
without that copy:
[A site that is down while the internet is bad](#a-site-that-is-down-while-the-internet-is-bad).)
Once its backup is recorded it holds the upgrade lock for
the rest of the run, so that no backup starts until the run ends, waiting
first, within the copy's limit, for one that began meanwhile (#3622,
backup runbook,
[The nightly backup](stewardship-backup-runbook.md#the-nightly-backup)).
When the running release has the off-site uploader, the
uploader copies the step-1 set and its answer decides instead, and the host
then holds the off-site copy lock for the rest of the run (backup runbook,
[Upgrading to the expand release](stewardship-backup-runbook.md#upgrading-to-the-expand-release)). There is no separate drain step: as in step 1, stopping
the background services is the drain (each finishes within its stop grace
period) while `web` keeps serving. Only then does it stop `web`, and from
there it follows
steps 3–6: `retarget-image` in the new image with the deployment's current
bulk send batch carried over when it is not the default 20 (there is no
bulk switch to carry since #2520); migration and grants only when step 4's
check answers anything but `t`; the static tree refreshed in place with the
replaced tree kept at `cache/static.PREVIOUS_DIGEST`; `web`, then `caddy`
(recreated only when its loaded Caddyfile or its image differs), then the remaining
online services; and the checks: health, every online service running and
healthy, `PARISHKIT_DEBUG_LOGGING=0` in every container, the Compose file
naming the new digest, the image each of `postgres`, `valkey` and `caddy`
really runs ([Service images](#service-images-3126)), the worker and
mail-dispatch documents rendering the carried bulk send batch, the application
version, the public origin's sign-in page (`/admin/login`) answering 200
within six tries, 5 seconds apart, and the worker and mail-dispatch
process counts; step 6 reads the service list from the re-rendered
Compose file, so a service the new release adds is started and checked. A
check that gets no answer from Docker fails the run too
([what to do](#a-check-that-could-not-look)). A
failure before `web` stops brings only the background services back; a
failure after `web` stops but before the retarget starts every online
service of the current file again; a failure from the retarget on leaves
`caddy`'s maintenance page up and says to re-run with the same digest or
roll back. If `web` had started by then but never became healthy, visitors may
see errors instead of that page: stop it with the command the last lines give.
Every step is timed, and the log is also kept on the host as
`/var/log/stewardship-upgrade-TIMESTAMP.log`, with the backup's result
appended to `/var/log/stewardship-backup.log`.

**Migrations that stopped partway** (a migration refused, the host or
PostgreSQL crashed, or the run was killed after `3. Retargeting`) leave part
of the release's migrations applied and the maintenance page up. Repeating
the run with the same digest finishes them: it finds `web` stopped, takes
its step-1 backup of the half-migrated database, has the uploader copy that
set off-site, applies the rest and only then starts the services. The
backup and the uploader's step-1 copy (`--require-digest`) admit the same
pending migrations, those that depend on the users swap, which every
release's migrations since that swap do
([operations specification](../specs/stewardship/operations/spec.md#users-upgrade-from-sign-in-rules),
*Recovery in every state*).

After a repeat, the restore point for going back is still the **first
run's** step-1 set: the previous image took it before any migration, its
manifest's `image` names the previous release, and its name and digest are
in the first run's `stewardship-upgrade-TIMESTAMP.log` and in
`stewardship-backup.log`. The repeat's own step-1 set (the newest, locally
and off-site) is the database as the first run left it, taken under the
new release, which its manifest names. Once any of the release's
migrations has applied, that set is half-migrated: `restore-check` with the
previous image reports `mismatch`, and with the new one `swap_pending`, and
it can't be restored
([#3871](https://github.com/epiphany40223/parishkit/issues/3871)): the
restored database would still need the rest of the release's migrations and
grants. Choose the first run's set, from before the update. Wherever this
guide or the run's own message says to restore the pre-upgrade backup after a
repeat, it means the first run's set.

If the repeat instead ends with `The backup did not complete with its
off-host copy; abandoning the upgrade`, the maintenance page stays up and
nothing is started; read the backup and uploader lines above it (also in
`stewardship-backup.log`).

First rule out a simple cause, since a restore drops what Families sent after
the first run's backup: `df -h` must show free space on the disk that holds the
runtime root, and `docker ps` must show `postgres` as healthy. If the disk is
full, free space and repeat the upgrade. Never delete anything under the
runtime root for that, above all no backup set: the first run's is the way
back. Never run a `docker ... prune` either: it can remove the release you may
have to go back to. Move large files that are not ParishKit's, or enlarge the
disk. If PostgreSQL does not run, see [Service images](#service-images-3126).
Don't restore for either. Go on here only if the disk has space, PostgreSQL is
healthy, and the repeat ends the same way again.

Until step 4's `database-grants` runs, the new
release's backup and uploader work against the previous release's grants
and tables. So restore the first run's set with the previous release
([Rollback](#rollback)) when:

- the uploader line is `{"state": "schema"}`: something pending is outside
  what it admits;
- the backup refused (`ERROR: backup refused or incomplete`) although the
  first run's backup succeeded: something pending is outside what it
  admits, or its login's grants differ from what the new release expects;
- the uploader printed no result, or `unavailable`, and the release notes
  change the backup or uploader logins' grants or the backup tables:
  repeating cannot fix that.

Any other uploader state is the off-site copy's own failure, as in the
[backup runbook](stewardship-backup-runbook.md#off-site-copies-to-google-drive):
fix it and repeat. If the cause is the server's internet connection, never
restore for that: see
[A site that is down while the internet is bad](#a-site-that-is-down-while-the-internet-is-bad).
For any other cause, if the same state returns on the repeat, restore the
first run's set the same way. A migration that refused because of the data,
which the run's own message says to restore for, fails the same way when
repeated.

Every Docker and Compose call of the host half has a time limit, far above
what it takes on a slow host, so a call that hangs ends the run with a
`TIMEOUT:` line in the log (what, the limit and the elapsed time) instead of
holding it: a minute for each question to Docker or PostgreSQL, 5 minutes
for the upgrade check, 10 for each command in the new image (collecting
the static files, rendering the check, `retarget-image`), an hour for the
pull, 35 minutes for each stop (a service's stop grace of up to 30 minutes,
and 5 more) and 50 for each start (`up --wait` with Compose's own
`--wait-timeout 900`, after such a stop). The run then takes the path any
failure there takes (below). GNU's `timeout` keeps these limits; where a
system has it as `gnutimeout` (Ubuntu 26.04), the host scripts run that
(#3563). The pre-upgrade backup runs in a named one-off
container like step 4's commands, with a limit of about 2 hours 41 minutes
(the backup's own limits, and 10 minutes more); a kill is logged, the
container is removed by name, and the upgrade is abandoned with the
background services restarted. The ssh to the host has a limit of its own
(`STEWARDSHIP_UPGRADE_TIMEOUT`, two days by default, above the host half's
worst case) and keepalives that end a session whose network has gone after
about an hour; what the host half then does is under
[If an upgrade was interrupted](#if-an-upgrade-was-interrupted). Without
`timeout` or `gtimeout` the script refuses before any ssh
(on a Mac, `brew install coreutils` provides `gtimeout`). A kill of either ssh call (this one or the pruning's, below) is
also appended to the operator log, `STEWARDSHIP_OPS_LOG` (default
`~/.local/state/parishkit/stewardship-ops.log`), since the host half may
still be running: check its log on the host.

After a successful upgrade or rollback it prunes old release images (#1661,
the operations specification's
[Production upgrades](../specs/stewardship/operations/spec.md#production-upgrades)
rules) with
[`tools/stewardship-prune-images.sh`](../../tools/stewardship-prune-images.sh),
uploaded and run the same way. Only images of `STEWARDSHIP_IMAGE_REPO` are
candidates; it keeps every image a container uses, the release just
started, the replaced release the run reported, and the
`STEWARDSHIP_KEEP_RELEASES` newest others (default 4), removes the rest by
image ID, then clears Docker's build cache (`STEWARDSHIP_KEEP_BUILD_CACHE=1`
keeps it). It prints each image removed or kept and the space freed, and
keeps that log on the host as `/var/log/stewardship-prune-TIMESTAMP.log`.
`STEWARDSHIP_PRUNE` defaults to `on`, which removes; the Administrator
approved that default (#1671) after reviewing a Production dry-run log.
`STEWARDSHIP_PRUNE=dry-run` lists what it would remove and removes nothing;
`STEWARDSHIP_PRUNE=off` skips pruning.
It prunes only when the host half's last line reports the replaced release
as a digest of `STEWARDSHIP_IMAGE_REPO`; when that line is missing,
reworded or empty, it warns and removes nothing. A re-run with the digest
already running replaced the release with itself, so the release before it
is not known by name; that run says so and skips pruning, and the next
upgrade prunes. A failed lookup of what to keep (other than an image that
is simply not on the host) stops the pruning before anything is removed. A
rollback keeps the release it rolls back from, because that release is the
one it just started. A pruning failure prints a warning and the upgrade still
exits 0. The pruning ssh is limited to `STEWARDSHIP_PRUNE_TIMEOUT` seconds
(default 1200, enough for about 70 images and the build cache); on expiry it
is killed, a `TIMEOUT:` line logs what was killed, the limit and the elapsed
time (also in the operator log), and the upgrade still exits 0, so check the
host's prune log. On the host, each docker call the pruning makes has its own
limit too (600 seconds; `STEWARDSHIP_PRUNE_CALL_TIMEOUT` when it is run
directly), logged the same way, and a killed call counts as a failed one. To
preview or prune without an upgrade, run it on the host directly (`--keep N`, `--protect IMAGE`, `--dry-run`,
`--keep-build-cache`; its header lists them):

```sh
ssh -o KexAlgorithms=sntrup761x25519-sha512@openssh.com -o ControlPath=none \
    HOST bash -s -- --dry-run < tools/stewardship-prune-images.sh
```

If the login may use Docker only through `sudo`, write
`HOST sudo -n bash -s -- --dry-run`.
The command's two ssh options require a post-quantum key exchange, as the
tools' own calls do ([Before you start](#before-you-start)). It refuses beside
an update
([On a server with the updater](#on-a-server-with-the-updater)), which after
an upgrade is a warning like any other pruning failure.

It does not do everything an upgrade may need. Connection limits are no
longer a one-time step: since #2333 step 4 sets them with
`database-grants --limits-only` before the migration, which covers the
earlier [worker connection limit](#worker-connection-limit-339) and
[mail dispatch connection limit](#mail-dispatch-connection-limit)
`ALTER ROLE`s too. It does not read the release notes for you,
check the host's disk space, or repeat a runtime
fallback (it refuses one instead). The operational log writer guard is
among the things the upgrade check itself verifies. It does install the
[text search extension](#text-search-extension-765) before every migration
it runs, since that step is safe to repeat.

The [operator helper scripts](stewardship-operator-scripts.md) cover the
steps around it: `tools/stewardship-ops/release.sh` makes a release, by
merging its release pull request, which is then tested in full before it is
published, and prints the digest to pass as `STEWARDSHIP_IMAGE`. (Merging it
on GitHub does as much; the release's notes then name the digest.) A release
that fails its tests stays a draft, which no upgrade is ever offered
([making a release](stewardship-operator-scripts.md#releases)).
`tools/stewardship-ops/predeploy-check.sh` is a read-only look, just
before running the upgrade, for background work it would interrupt and
Families who are active.

Two recorded runs, both without a schema change (#460): the validation
deployment from v0.3.9 to v1.0.0 took 126 s with `web` down for 18 s (pull
19 s, static collection 5 s, render and advisory check 5 s, background stop
6 s, backup and off-host copy 28 s, `web` stop 2 s, retarget 3 s, static
refresh under 1 s, `web` and `caddy` start 12 s, the other 16 online
services 36 s, checks 8 s); the Production deployment from v1.0.0 to
v1.1.0 took 137 s with `web` down for 22 s. The migration and grants path
was rehearsed on the
[local laptop environment](stewardship-local-environment.md) on 2026-10-04,
whose `deploy` runs this host half in local mode on a seeded deployment: a
build carrying a migration was refused before anything stopped without the
override, and with it step 4 ran `migration` then `database-grants` in 3 s
(30 s in all, `web` down 8 s); the image-only rollback attempted afterwards
was refused before anything stopped, as [Rollback](#rollback) says; and a
backup the backup worker refused abandoned the upgrade with the background
services restarted and `web` never stopped. The remaining abandon paths (a
failed stop, a failed retarget, a partial static refresh) are exercised only
by the script's stand-in tests so far; #460 tracks their rehearsal. For a
release that announces a schema or grant change, run the script with
`STEWARDSHIP_SCHEMA_CHANGE=1` and watch step 4, or take the manual steps
above.

#### If an upgrade was interrupted

This is for an upgrade or a rollback by hand. For an update of the updater's
own, see [On a server with the updater](#on-a-server-with-the-updater).

Keep the window open and the computer awake until the last line. If the
connection breaks all the same, the window is closed, or somebody presses
Ctrl-C on the computer where the script was started, only the view ends: the
server gets no signal. How far the run was then decides what it does
([#4086](https://github.com/epiphany40223/parishkit/issues/4086)):

- **Before `3. Retargeting the image`, on a site that was up:** the command
  in hand finishes or reaches its limit. The run then ends at its next step
  and starts again what it had stopped, which may take up to 50 minutes. The
  site is then as it was before.
- **From that step on, or if web was down when the run began:** the run goes
  on to its end, though nobody sees it. If it ended there, the maintenance
  page would stay up until somebody came back. (Where the server's `tee` has
  no `-p`, the run ends at its next output all the same. Ubuntu's has it.)

The server may notice a lost network only after many minutes. Until then the
run goes on as if you watched, so it may also have done the whole upgrade. The
log says which.

A script started at a prompt on the server is different, also when you reached
that prompt with `ssh`: Ctrl-C there is a signal, and so is the end of that
terminal or connection (HUP). Either ends the run at once, also while the site
is down. So work in `tmux` there.

Before you repeat a run that did not end in front of you, look on the server:

1. Read the last lines of the newest `/var/log/stewardship-upgrade-*.log`, or
   `stewardship-rollback-*.log`. They say how the run ended and what to do.
2. Make sure that it no longer runs:
   `ps -eo pid,etime,args | grep '[s]ha256:'` shows nothing, and `docker ps`
   shows no container whose name has `-upgrade-` or `-rollback-` in it. If it
   still runs, wait for its end.
3. If the log says `all N online services healthy`, the run is done: repeat
   nothing. Otherwise do what the last lines say, or run the same command
   again.

A new run refuses with "Another upgrade or rollback still runs on this server"
beside one that is past its backup. It does not see one that is not yet that
far, so look first.

**After a `kill -9`, or if the server restarted during an upgrade,** there is
no last line, and the site may work while the services that send email, refresh
the data and report problems stay stopped: Docker starts nothing again that was
stopped on purpose. Look in the run's log for "3. Retargeting the image" and
for "web is not running: repeating a run". If it has one of them, start nothing
by hand: run the same command again. Only if it has neither, see what runs, and
start what is stopped:

```sh
sudo docker compose ls --all
sudo docker compose -f COMPOSE_FILE -p PROJECT config --services
sudo docker compose -f COMPOSE_FILE -p PROJECT ps
sudo docker compose -f COMPOSE_FILE -p PROJECT up --detach --wait SERVICES
```

The first shows the project and its file. SERVICES are the names that the
second lists and the third does not show as running. A run that finds `web` running but other
services stopped names them, and names them again with the command if it fails
before it stops `web`. It starts them only at its own good end. If somebody
stopped one on purpose, leave that one out.

### Database connection sources (#2111)

The release that adds PostgreSQL's per-login source rules (operations
specification,
[Database connection sources](../specs/stewardship/operations/spec.md#database-connection-sources))
ships alone, with no migration, in a normal nightly window. It also
carries the [database inspection login](#database-inspection-login-2148)
(#2148), which is a grant change, so run the
[scripted upgrade](#scripted-upgrade) with `STEWARDSHIP_SCHEMA_CHANGE=1`
(pk-local: `deploy --schema-change`). The upgrade check answers `f` (or
fails with `role "pk_stewardship_inspect" does not exist`), and step 4
runs the migration, which finds nothing to apply, and `database-grants`,
which creates the login. Without the variable the script refuses in step 1
with `The upgrade check expects migration or grants to change something.`
before anything stops; repeat it with the variable. Like the upgrade to
the [restore lock table](#restore-lock-table-2625) release, it stops
everything but `caddy`: right after step 3 the log shows

```text
==> HH:MM:SS (+Ns) 3. Full stop: the database layout changes (networks or PostgreSQL's command)
    network backend differs from the rendered one (ip_range)
    postgres is on backend but rendered on backend offline-admin-recovery ...
    postgres and valkey run with the rendered networks and command
```

followed by the source rules' reload and check, steps 4 to 6, and the
source check from every service. `caddy` keeps running and serves the
maintenance page the whole time; the full stop adds a minute or two (PostgreSQL's shutdown and
start). No volume is touched: every data path is a bind mount.

The full stop cannot run while a one-off container does, and cron starts two
every five minutes. The run waits up to two minutes for them to end, and tries
the full stop again, three times in all, when one starts or ends in the middle
of it. The log then shows either or both of:

```text
    waiting up to 120s for one-off containers to end: backup-worker
    a one-off container most likely ran, started or ended meanwhile; trying the full stop again (2 of 3):
    | FAILED: removing the containers (exit 1):
    |     | Error response from daemon: No such container: ...
```

Neither needs any action, nor do the lines after a `|`, which only say why it
tries again. Together they keep the site down at most five minutes longer than
the full stop itself.

**Success** is the usual last line, `Upgraded to IMAGE in Ns; all N online
services healthy`, with exit status 0, and then one backup run by hand.
The upgrade's own step-1 backup ran before the full stop, on the old
networks, so right after the rollout run `run --rm backup-worker` as the
backup runbook's [nightly backup](stewardship-backup-runbook.md#the-nightly-backup)
says. Its JSON line must show `"backup_recorded": true`; keep its manifest
digest off the host as usual. That proves the backup worker connects from
its new network. Then prove the off-site copy, which leaves through
`application-egress` (the full stop recreated it): on a release before the
off-site uploader's
[contract](stewardship-backup-runbook.md#upgrading-to-the-contract-release)
the backup line itself carries an `offsite` field whose `state` must be
`uploaded`; from the contract release on, the backup has no route out and
no `offsite` field, so run
`docker compose ... run --rm backup-uploader upload --config UPLOADER_CONFIG --wait-lock 1800 --require-digest DIGEST`
with that manifest digest, whose `required_copy` must be `uploaded`. A
refusal (one generic line, exit `2`) means the next cron run would fail
too, and a `failed` state means the off-site copies would stop: find the
cause before the window ends, or roll back. A `busy` state means another
run held the off-site copy lock; that run copies this set too, so repeat
the check to see `uploaded`. `not_configured` is right only on a
deployment with no off-site copy set up, such as pk-local.

To see the rules in force, ask
PostgreSQL which file it read:

```sh
docker compose -f COMPOSE_FILE -p PROJECT exec -T postgres \
  psql -U pk_stewardship_operator -d DATABASE -Atc 'SHOW hba_file'
```

It prints `/etc/postgresql/hba/pg_hba.conf` (the rendered rules); the
stock file in the data directory means the rules are not in force. Every
later upgrade finds the networks unchanged and prints no full stop, unless
it moves [PostgreSQL's image](#service-images-3126).

To run the upgrade's hba check by hand, render it in the running image as
step 1 renders the upgrade check (same isolation, runtime root read-only):
`pk-stewardship hba-check --config /run/operator.yaml`, saved as
`hba-check.sql`. Feed it to psql on its input with the `since` variable,
which the query needs (without it psql reports a syntax error):

```sh
docker compose -f COMPOSE_FILE -p PROJECT exec -T \
  -e PGOPTIONS='-c default_transaction_read_only=on' postgres \
  psql -U pk_stewardship_operator -d DATABASE -At -v ON_ERROR_STOP=1 \
  -v since=-infinity < hba-check.sql
```

`since=-infinity` checks the file alone: the mount, the digest and the
parse, but not when PostgreSQL last loaded it. The answer is the first
condition that fails, in this order:

- `hba_file_not_mounted`: PostgreSQL's `hba_file` is not the mounted path
  (it was not recreated with the new command).
- `hba_file_differs`: the mounted file is not byte for byte the rendered
  one.
- `hba_file_invalid`: the file has errors (`pg_hba_file_rules` reports an
  error row), so a reload keeps PostgreSQL's previous rules.
- `hba_reload_pending`: PostgreSQL has not loaded its configuration since
  `since`. It never comes from `since=-infinity`. With `since=infinity`,
  the form the script runs before its reload, every state answers this
  when the three conditions above hold, so there it is the expected
  answer, not a failure. To check a reload by hand, read
  `SELECT clock_timestamp()` just before `SELECT pg_reload_conf()` and pass
  that time as `since`.
- `t`: every condition holds.

The check is indirect; the source check (`database-sources`, which the
upgrade runs in step 6) is what proves which rules are in force.

**Failure**, and what to do. Every case below leaves the maintenance page
up unless it says otherwise, and the run is safe to repeat with the same
digest: a repeat finds the stopped or partly recreated project and, before
anything else, prints `Finishing the full stop an earlier run began` and
finishes it, so its checks and backup see a running database:

- `One-off containers of stewardship are still running (backup-worker)`, just
  before `The full stop did not finish`, usually after `TIMEOUT: waiting for
  one-off containers of stewardship to end`: a backup or an upload ran longer
  than the run waits. Wait for it, then repeat the run; see
  [A one-off container that does not end](#a-one-off-container-that-does-not-end).
- `No such container`, `active endpoints` or `container is running` just
  before `The full stop did not finish`: one-off containers started or ended in
  the middle of every try. There is nothing to fix; repeat the run.
- `TIMEOUT: trying the full stop again gave up after Ns (limit 300s)`: the
  tries took too long to start another. The lines after it say what stopped
  the last one; repeat the run.
- `FAILED: ...` or `TIMEOUT: ... killed after Ns (limit Ns)`, then `The
  full stop did not finish`. The line names the step that failed
  (stopping, removing, a network, starting `postgres` and `valkey`). Look
  at `docker ps --all` and `docker compose ... logs postgres`, fix the
  cause, and repeat the run.
- `FAILED: starting postgres and valkey` with `Pool overlaps with other
  one on this address space` (or similar) in the lines below it: another
  network on the host overlaps a subnet the deployment YAML's
  `runtime_network` names; `docker network ls` and `docker network
  inspect` show which. Fix that, then repeat. To roll back instead while
  `postgres` is down, first put the previous images back by hand
  ([Service images](#service-images-3126)).
- `After the full stop the database layout still differs from the
  rendered one`: something recreated a network or PostgreSQL differently
  from the file (the lines below it say what). Look at `docker network
  inspect` and `docker inspect` for the named one, fix it, and repeat.
- The hba check fails (`The hba check failed: ...`): fix forward with a
  release that corrects the rules, or roll back.
- `Could not render the hba check in IMAGE`, `Could not reload
  PostgreSQL's configuration` or `TIMEOUT: the wait for the hba reload
  stopped after Ns (limit 30s)`: the target image or PostgreSQL did not
  answer (a `TIMEOUT:` line above names a killed step). Look at `docker
  compose ... logs postgres`, then repeat with the same digest, or roll
  back.
- The run ends with `Upgraded to IMAGE, but NOT healthy:` and a line
  `SERVICE: database sources differ from the rendered rules`. The source
  check's output above it names the login, the source address and the
  service. The site stays up if web is healthy. A login `allowed` from a
  source the rules do not list is a security failure: roll back now. A
  login `refused` where it should be allowed stops that service; fix
  forward or roll back.

**Rollback** from this release goes back to a release without the source
rules, and needs the same full stop in the other direction. Run the
[scripted rollback](#scripted-rollback) from a checkout of **this** release
(or a later one), never of the previous release: the host half is uploaded
from the checkout you run it from, and only this release's has the full
stop. The previous image's `retarget-image` renders the old networks, so
the log again shows `3. Full stop: the database layout changes (networks or
PostgreSQL's command)`, now with
`network backend differs from the rendered one (ip_range)` and `postgres is on backend
offline-... but rendered on backend`; the source rules' step says none are
rendered; and the run ends `Rolled back to IMAGE in Ns; all N online
services healthy`. `SHOW hba_file` (above) then prints the data
directory's own `pg_hba.conf`, the stock rules. The database is never
touched, so no restore is needed. The `config/services/pg-hba` directory
stays behind, unused; the next upgrade rewrites it.

The previous release's own checkout cannot do this rollback: its step 6
fails with `network ... has active endpoints` and leaves `web` removed with
the maintenance page up. If that happened, run the rollback again from this
release's checkout; it finishes the change.

`pk-restore` does the same full stop in its step 7 when a set from before
this release is restored with an image that has the rules (see the backup
runbook's [Scripted same-host restore](stewardship-backup-runbook.md#scripted-same-host-restore)).

#### A one-off container that does not end

The full stop refuses while a one-off container runs, so the site stays down
until that container ends and the run is repeated. Most end within minutes.

1. Find its name, and how long it has run: `docker ps`.
2. Know how long it may take. A backup takes a minute or so on a parish
   database; its own limits end it after about two and a half hours at most,
   the 30 minutes included that a scheduled one may wait for another backup. An
   upload takes minutes, and starts nothing new after four hours.
3. See whether it works. Both print their result only at the end, so
   `docker logs NAME` shows little before that. Run
   `docker stats --no-stream NAME` twice, a minute apart: while `NET I/O` or
   `BLOCK I/O` grows, it works. Let it finish, then repeat the run.
4. Treat it as hung only if neither number has moved for ten minutes and, for
   a backup, no other backup runs that it could be waiting for. Then stop that
   exact container by name, `docker stop NAME`, never by pattern:
   - a `backup-uploader`, as
     [Stopping a running uploader](stewardship-backup-runbook.md#stopping-a-running-uploader)
     says: the next copy of that set starts again;
   - a `backup-worker`: only that one set is lost. The upgrade's own backup
     was taken before `web` stopped, a set without its manifest is never used,
     and a later run writes a new one;
   - anything else was started by a person: ask them first.

   Then repeat the run, and look into why it hung before the next upgrade.

#### A check that could not look

After the services have started, the host half asks Docker what its checks
need to know. It asks twice, for a minute at most each time, for the online
services, their states, the containers with their settings, and the running
services. With no answer, the run ends as failed, with a line `could not
check ...` that names what was not checked and the command to look with
([#3494](https://github.com/epiphany40223/parishkit/issues/3494)). Nothing
was found wrong there, so it is no reason to roll back. Wait until
`docker ps` answers on the host, then run the line's command there:

- *The services, and everything after them.* Every service must run, and be
  healthy where it has a health check. The other checks were not made either:
  go on with the commands below and the [images](#service-images-3126), and
  open the site's `/admin/login` in a browser.

  ```sh
  docker compose -f COMPOSE_FILE -p PROJECT ps --all
  ```

- *Debug logging.* Each container's name, then its setting, which must be `0`
  or missing:

  ```sh
  docker inspect --format '{{println .Name}}{{range .Config.Env}}{{println .}}{{end}}' \
    $(docker ps --quiet --filter label=com.docker.compose.project=PROJECT) |
    grep -E '^(/|PARISHKIT_DEBUG_LOGGING=)'
  ```

- *The database sources from each service named.* The answer must say
  `database sources match the rendered rules`; what another answer means is
  under [Database connection sources](#database-connection-sources-2111). The
  second command is for a service with a profile, which does not keep
  running, such as `migration` or `credential-installer-metrics`; any other
  has to run first.

  ```sh
  docker compose -f COMPOSE_FILE -p PROJECT exec -T SERVICE \
    pk-stewardship database-sources --config ROOT/config/services/SERVICE.yaml
  docker compose -f COMPOSE_FILE -p PROJECT run --rm -T SERVICE \
    database-sources --config ROOT/config/services/SERVICE.yaml
  ```

If all of it is as it should be, the upgrade is good. Otherwise repeat the
run with the same digest. Repeat it too when it said `now lists no online
services, or Compose could not read it`: `web` serves, but the background
services were not started. `names no service to ask` is a fault of the
release's Compose file: report it; a repeat does not help.

The service images and each source check are asked only once. A line
`could not compare the image ...` or `the source check did not finish ...`
then means the same: look by hand, or repeat the run.

A line `... does not serve the sign-in page ...` comes after six tries. Open
`/admin/login` on the public origin in a browser. If it opens there, the
site is up again. If it does not, mend what the line names first (the
certificate, port 443, `caddy` or `web`). By itself it is no reason to roll
back. Under the [updater](#on-a-server-with-the-updater), the site stays held with its
scheduler stopped, so scheduled work waits, until `--resume` has run
(which then usually needs no downtime).

### Service images (#3126)

A release pins the images of `postgres`, `valkey` and `caddy`. The
[scripted upgrade](#scripted-upgrade) and the
[scripted rollback](#scripted-rollback) move each running service to the
pinned image (operations specification,
[Production upgrades](../specs/stewardship/operations/spec.md#production-upgrades),
*Service images*). Upgrades made with a checkout from before this did not move
`postgres` or `valkey`, so the first one made with it may also catch up on an
image an earlier release already pinned.

**What you see.** Every run ends with one line that names what really runs:

```text
    service images: postgres postgres:18.7-trixie (5bf055c7e002), valkey valkey/valkey:9.2.2 (4f4df4329a29), caddy caddy:2.11.9-alpine (003a97808e78)
```

A run that moves nothing prints nothing else about images. One that moves
only Valkey also shows, in steps 1 and 3:

```text
==> HH:MM:SS (+Ns) 1. Fetching the image valkey moves to
    valkey runs valkey/valkey:9.2.1@sha256:..., not the release's valkey/valkey:9.2.2@sha256:...
==> HH:MM:SS (+Ns) 3. Recreating valkey on its new image (postgres keeps running)
    valkey runs valkey/valkey:9.2.1@sha256:..., not the release's valkey/valkey:9.2.2@sha256:...
    valkey restarted: expect one "Sign-in rate limiter state was lost" alert (limiter_state_lost), which clears by itself about five minutes after web starts
```

The fetch happens while the site is up. The recreate adds about ten seconds to
the time `web` is down (Valkey's first health check comes after ten). A service
whose container is missing, stopped, restarting or not healthy is recreated
too; step 1 then says `1. Checking the release's image for SERVICE` and what is
wrong. When PostgreSQL's image moves, step 3 says
`3. Full stop: PostgreSQL's image changes` instead and recreates both, as in
[Database connection sources](#database-connection-sources-2111): a minute or
two, and at most five more while cron's one-off containers run.

**The alert.** Recreating Valkey, alone or in a full stop, opens the alert
"Sign-in rate limiter state was lost" (`limiter_state_lost`): the sign-in limiter
sees a new Valkey. It needs no
action and clears by itself after five healthy minutes. Look into it only if
it stays open longer.

**Refusals before anything stops.** The site keeps running in each case,
unless the run repeats one that had already left the maintenance page up: the
page then stays. The run's last lines say which.

- `Could not ask IMAGE which service images it pins`, or
  `The release names no image digest for SERVICE`: the release image did not
  answer, or is not one of this project's. Check the digest and repeat.
- `Could not fetch ...`, with a `TIMEOUT:` line when the fetch passed its
  limit of an hour: the registry did not answer. Repeat later.
- `... would move PostgreSQL from major version 18 to 19`: do not work around
  this. The new image would not open the database; it would start on another,
  usually empty, one. The release notes of such a release must say how the
  data is upgraded; until then stay on the current release.
- `... would move PostgreSQL to an image built on another Debian release`
  (`pgdg13 to pgdg14`): the same advice. The new image would open the
  database, but its C library may sort text differently, so text indexes must
  be rebuilt first or they give wrong answers without an error.
- `... would move Valkey back from 9.2.2 to 9.1.4`: see the rollback below.
- `Could not tell which ... version the move is from or to`, or
  `Docker names no image digest for the running ... container`: the container
  was not created from this project's Compose file. Look at
  `docker inspect --format '{{.Config.Image}}' CONTAINER`, and compare it
  with the file's `image` for that service. For `postgres` or `valkey`, if
  the version is the same, `docker compose ... up --detach --wait
  --force-recreate --no-deps SERVICE` recreates it from the file; do that in a
  quiet moment, since the site loses it for a few seconds.

**Refusals after `web` stopped.** The maintenance page stays up, no data is
lost, and repeating the run with the same digest is safe:

- `One-off containers of PROJECT are still running (...)`, and then `The full
  stop did not finish`: a backup or an upload ran longer than the run waits for
  it (two minutes). See
  [A one-off container that does not end](#a-one-off-container-that-does-not-end).
- `Could not compare the images postgres and valkey run with the rendered
  ones`: Docker did not answer; the line before says what failed. Repeat.
- `postgres and valkey were recreated but do not run the rendered images`: the
  next lines say what runs instead. Look at
  `docker compose -f COMPOSE_FILE -p PROJECT ps --all` before repeating.
- `Could not show that postgres can start on IMAGE; refusing the full stop`,
  only in a run that finishes an earlier one: the Compose file names a
  PostgreSQL image of another version, most likely after a retarget by hand.
  Run `retarget-image` with the right digest (below), then repeat.
- `postgres does not run`, or `The full stop did not finish` for any other
  reason: see the next paragraph.

In the final check, `NOT healthy:` with `SERVICE runs ...`: `web` is serving,
but that service does not run the release's image. Repeat the run.

**A new image that does not start** leaves the maintenance page up. Read
`docker compose -f COMPOSE_FILE -p PROJECT logs SERVICE`, fix the cause and
repeat the run with the same digest, or roll back. It is no reason to restore
the database.

- *Valkey:* run the [scripted rollback](#scripted-rollback). If the release
  moved it to a new line (9.2 to 9.3), that is refused until its data
  directory is emptied, as *What a rollback does* says below.
- *PostgreSQL:* put the previous images back by hand first, because the
  rollback's check and backup need a running database. Without that, the
  rollback only tries the new image once more and stops.

  `PREVIOUS_DIGEST` is in the log of the **first** run that failed
  (`/var/log/stewardship-upgrade-TIMESTAMP.log` on the host), in the line
  `Upgrading PROJECT (...) from PREVIOUS_DIGEST to NEW_DIGEST`; a repeat's log
  names the new digest twice. `docker compose ls --all` gives `COMPOSE_FILE`.
  With every online service still stopped, and `caddy` running (it shows the
  maintenance page), run on the host:

  ```sh
  docker run --rm --init --network none --user 10001:10001 --read-only \
    --cap-drop ALL --security-opt no-new-privileges:true \
    --tmpfs /tmp:rw,nosuid,nodev,noexec,mode=1777 \
    --mount type=bind,source=RUNTIME_ROOT,target=RUNTIME_ROOT \
    --mount type=bind,source=/path/to/deployment.yaml,target=/run/operator.yaml,readonly \
    PREVIOUS_DIGEST retarget-image --config /run/operator.yaml --image PREVIOUS_DIGEST
  docker compose -f COMPOSE_FILE -p PROJECT rm --stop --force postgres valkey
  docker network prune --force --filter label=com.docker.compose.project=PROJECT
  docker compose -f COMPOSE_FILE -p PROJECT up --detach --wait postgres valkey
  ```

  The first writes the previous release's files again. The second and third
  remove the two containers and this project's unused networks, so that the
  last one works whether or not the release also changed the database networks;
  `caddy` keeps its own. No data is touched: it is in the runtime root, and the
  major version is the same. Then run the
  [scripted rollback](#scripted-rollback) to `PREVIOUS_DIGEST`. If the previous
  PostgreSQL does not start either, the new image was not the cause: read its
  log before anything else.

**What a rollback does to each service.** It moves each one to the image the
previous release pins, with the same steps and the same lines:

- `postgres`: back to the older minor version, through the full stop. The data
  needs nothing, since the format is the same within a major version. Another
  major version is refused.
- `valkey`: back to the older patch, recreated alone. Valkey 9.2.2 and 9.2.1
  write the same file format. An older line (9.2 to 9.1) is refused, because
  it may not start on the newer line's files. To go back that far, with every
  online service but `caddy` stopped (the maintenance page is then up), stop
  and remove the `valkey` container, empty the deployment's `valkey` data
  directory (it holds no authoritative data, #2450), and run the rollback.
- `caddy`: back to the older image in step 6, with no other effect.

Run the rollback from a checkout with this change. An older checkout's rollback
leaves `postgres` and `valkey` on the newer images. They keep working with the
previous release, and the next upgrade from a current checkout moves them.

**By hand.** The images the release pins:

```sh
docker run --rm --network none --entrypoint python NEW_DIGEST -c \
  'from parishkit.stewardship import runtime_topology as t; print(t.POSTGRES_IMAGE, t.VALKEY_IMAGE, t.CADDY_IMAGE, sep="\n")'
```

and what runs:

```sh
docker inspect --format '{{.Config.Image}}' \
  $(docker compose -f COMPOSE_FILE -p PROJECT ps --quiet postgres valkey caddy)
```

Compare the digests, and for PostgreSQL the major version, before anything
stops; `docker pull` what differs. After step 3, and before step 4, run
`docker compose -f COMPOSE_FILE -p PROJECT up --detach --wait --force-recreate --no-deps SERVICE`
for `postgres` or `valkey`, whichever differs. Step 6 recreates `caddy`.

[`pk-restore`](stewardship-backup-runbook.md#scripted-same-host-restore)
recreates `valkey` on the image the restored release pins. It leaves
`postgres` on the image it runs, which the next scripted upgrade moves, unless
the database layout changes: its full stop then starts both on the restored
release's images, without the version checks above.

### Users upgrade (#952)

The release that turns sign-in rules into users converts the configuration
offline between two migrations, in the order the operations specification's
[users upgrade](../specs/stewardship/operations/spec.md#users-upgrade-from-sign-in-rules)
fixes. Its last migration refuses an unconverted configuration, so step 4
becomes, with every online service stopped:

1. `run --rm database-provision database-grants --limits-only --config PROVISION_CONFIG --confirm-deployment UUID`:
   the [connection limits](#connection-limits-2333), as step 4 always sets
   them first.
2. `run --rm migration migrate --config MIGRATION_CONFIG --users-upgrade-base`:
   every migration except the swap and what depends on it.
3. `run --rm database-provision database-grants --config PROVISION_CONFIG --confirm-deployment UUID`.
4. `run --rm admin-recovery upgrade-users --config RECOVERY_CONFIG --confirm-deployment UUID --preview`:
   read the Administrators it lists. Before the release, the Portal users
   page's Upgrade preview showed the same list, so any missing address was
   already added.
5. `run --rm admin-recovery upgrade-users --config RECOVERY_CONFIG --confirm-deployment UUID --operation-id NEW_UUID --operator-name NAME --reason REASON --confirm-administrators ADDRESSES`,
   with `ADDRESSES` exactly the preview's list, comma-separated.
6. `run --rm migration` and `database-grants` again, as step 4 always does.

The configuration files are the services' own under `config/services/`
(`migration.yaml`, `database-provision.yaml`, `admin-recovery.yaml`). The
scripted upgrade runs these six when given the conversion's inputs, all
four or none, with `STEWARDSHIP_SCHEMA_CHANGE=1`:

```sh
STEWARDSHIP_USERS_OPERATION=NEW_UUID STEWARDSHIP_USERS_OPERATOR='NAME' \
STEWARDSHIP_USERS_REASON='REASON' STEWARDSHIP_USERS_ADMINISTRATORS=ADDRESSES \
STEWARDSHIP_SCHEMA_CHANGE=1 STEWARDSHIP_HOST=HOST STEWARDSHIP_UUID=UUID \
STEWARDSHIP_PROJECT=PROJECT \
STEWARDSHIP_IMAGE=IMAGE@sha256:DIGEST tools/stewardship-upgrade.sh
```

It refuses before anything stops when they are partial or malformed, and
for a rollback. Without them, it stops at the swap's refusal with the
maintenance page up and nothing of the swap committed; repeat it with them.
The local environment's `deploy --schema-change` passes the same variables.

Every stop in this step 4 (no inputs, a refused conversion, a failed final
migration, a failed `database-grants`, an interruption) leaves only the
swap pending, which every online service refuses, so the maintenance page
stays up until a repeated run finishes. The repeat runs from step 1: its
backup admits a database with only the swap pending (that set restores
exactly this state; `restore-check` reports it as `swap_pending`, see the
[backup runbook](stewardship-backup-runbook.md#restore-for-real)), and
because `web` was already stopped when it began, a failure before its
retarget starts nothing and leaves the maintenance page up rather than
starting services that would refuse the schema.

A base migration that stopped partway (a failure or its time limit) leaves
migrations outside the swap pending too, which no backup admits. Repeat
the run the same way, with the same digest and the `STEWARDSHIP_USERS_*`
variables, within 24 hours of the first run's backup: its step-1 backup
then finds that state and reports the first run's backup instead of taking
one (`backup --users-upgrade-resume`). That backup, taken before anything
changed, stays the upgrade's restore point (with the previous release); the
run prints `REUSED BACKUP:` with its time and manifest digest, and
`stewardship-backup.log` records the line. Only the scripted repeat passes
that option, and only when the documents already name the release, so a
first run always backs up. Without the variables, or after 24 hours, the
backup refuses and the maintenance page stays up: fail forward with a
repeat within the window, or roll back by restoring the pre-upgrade backup
with the previous release ([Rollback](#rollback)); an image-only rollback
refuses a changed schema.

Every step-4 command of the script runs under a time limit (30 minutes for
each migration, 15 for the conversion, 10 for the preview and each
`database-grants`), in a one-off container named after the project, the
run and the step (`PROJECT-upgrade-TIME-PID-STEP`). A command that exceeds
it is killed, and the log records a `TIMEOUT:` line naming it with its
limit and elapsed time; the script then kills and removes that container by
name (`docker kill`, `docker rm --force`) and logs it, since stopping the
`docker compose run` client alone leaves the container running. The run
stops with the maintenance page up. Ctrl-C or a kill (INT, TERM or HUP) of
the host half does the same at once, also during the release pull, the
backup, the off-site copy or a start or stop (a one-minute question to
Docker or PostgreSQL, the source rules' check or a step of the database
layout's full stop, at most 10 minutes, ends first), with an
`INTERRUPTED:` line in the log, and it ends with 128 plus the signal's
number. A run that fails or is interrupted before the retarget first starts
again what it had stopped, which may take up to 50 minutes; a further signal
does not end that. Its last line then says what started again or, if some
did not, what is still stopped and the command that starts it. (When the
updater ran it, that line gives no command. The updater's own last lines say
what to do, on its screen and in
`/var/log/parishkit/stewardship-update.log`.) Never use `kill -9`: it ends
the run at once, with the services still stopped and no last line
([what to do then](#if-an-upgrade-was-interrupted)). The host
half refuses to start (exit 2) when one of HUP, INT, TERM or CHLD was
ignored when it started (under `nohup`, for example), since an interrupt
could then not stop it cleanly. A dropped ssh session, or a
Ctrl-C where the script was started from, delivers no signal: see
[If an upgrade was interrupted](#if-an-upgrade-was-interrupted), also before
you repeat a run that did not end in front of you. A step-4 command that fails
has all of its output printed and logged after a `FAILED:` line, not only
its last line, less what may carry database values: a PostgreSQL `DETAIL`
line is withheld, and a Python traceback is reduced to its exception's
class. The operator commands themselves print only the exception's class and
SQLSTATE (or a configuration refusal's own sentence), never its message.

If the conversion refuses (a list that differs from the preview's, or SQL's
last-Administrator guard), the configuration keeps its sign-in rules, the
swap is not installed and the services stay down. `recover-admin` and
`preview-admin-recovery` work on this schema, before and after the
conversion, as [Admin-access recovery](stewardship-runtime.md#offline-work-and-upgrade-boundary)
describes, so add or restore the missing Administrator and repeat the
conversion with a new operation ID (a refused one is terminal). An
interrupted run resumes with the same operation ID. Once the conversion has
activated, the previous release cannot run on the configuration: fail
forward, or restore the pre-upgrade backup together with the previous
release.

### The backup key switch (#2548)

The one deployment installed before the openssl backup key switched to it
once, in an attended upgrade to `stewardship-v1.37.0` (2026-12-04), which
took the new public key as two extra settings and installed it as the
`backup_data` file right after its migration committed. That switch's
steps, its re-run and by-hand rollback paths, and the follow-up in the
backup runbook are in
[this runbook as of that release](https://github.com/epiphany40223/parishkit/blob/stewardship-v1.37.0/docs/guides/stewardship-deployment-runbook.md#the-backup-key-switch-2548);
the code only the switch used was then removed
([#2564](https://github.com/epiphany40223/parishkit/issues/2564)). Every
installation since starts with the openssl key, and an upgrade never
installs or replaces a backup key: when the installed `backup_data` file
holds no admitted key (the old X25519 line, say), the new image's upgrade
check refuses before anything stops. Install a key as the backup
runbook's
[Installing the public key](stewardship-backup-runbook.md#installing-the-public-key)
says. The Admin portal's **Backup encryption key** page does not help
here: it keeps the configured key for backups, but never writes the
`backup_data` file that the upgrade check reads, so the upgrade still
needs the file installed.

### Report email conversion (#1786)

The release that brings report emails converts the Daily and Weekly
digests in step 4, after the migrations and `database-grants`:
`run --rm admin-recovery upgrade-reports --config RECOVERY_CONFIG --confirm-deployment UUID`.
The scripted upgrade runs it on every upgrade, needs no inputs, and does
nothing once nothing is left to convert. The operations specification's
[report email conversion](../specs/stewardship/operations/spec.md#report-email-conversion)
lists what to do if the migration or the conversion refuses. In short: if
the migration refuses because a digest send is unfinished, restore the
pre-upgrade backup with the previous release ([Rollback](#rollback)), let
the send finish and upgrade again; if `upgrade-reports` fails after the migration, fix the
cause and repeat the run (fail forward). The later release that retires
the digests (#1834, migration 0171) needs the conversion done first: the
scripted upgrade refuses it in step 1, with nothing stopped or changed,
while the database has not applied the conversion's migration or still
has a digest definition; deploy the conversion's release first, then the
later one. If its migration refuses anyway, 0161 may already have
committed: restore the pre-upgrade backup with the previous release
([Rollback](#rollback)) before anything else, then upgrade through the
conversion's release. Run the precheck before the
window, with the previous release still running, through the operator
login as the backup runbook does for its queries. Every count must be 0:

```sql
SELECT
  (SELECT count(*) FROM stewardship_schedule_occurrence o
     JOIN stewardship_schedule_definition d ON d.id = o.definition_id
     WHERE d.kind IN ('daily_digest', 'weekly_digest')
       AND o.state IN ('pending', 'running', 'delivery_unknown')) AS sends,
  (SELECT count(*) FROM stewardship_outbox_message
     WHERE purpose IN ('daily_digest', 'weekly_digest')
       AND state NOT IN ('delivered', 'permanent_failure', 'cancelled'))
     AS messages,
  (SELECT count(*) FROM stewardship_task_run
     WHERE task_type IN ('daily_digest_prepare', 'daily_digest_finalize',
       'weekly_digest_prepare', 'weekly_digest_finalize')
       AND state IN ('queued', 'running', 'retry_wait', 'abandoned'))
     AS tasks;
```

Resolve any old stuck one first (Sent mail, Background work). This query
lists the failed digest sends the conversion may owe again (it does not
leave out sends a restore hold or post-close resolution covers, skipped
dates, Testing or removed digests, so it can list more than are owed);
each digest owed one gets one coalesced catch-up report to its
Administrators after the upgrade:

```sql
SELECT d.kind, o.slot FROM stewardship_schedule_occurrence o
  JOIN stewardship_schedule_definition d ON d.id = o.definition_id
  WHERE d.kind IN ('daily_digest', 'weekly_digest') AND o.state = 'failed'
    AND NOT EXISTS (SELECT 1 FROM stewardship_schedule_fulfillment f
      WHERE f.definition_id = o.definition_id AND f.mode = o.mode
        AND f.target = o.target AND f.slot = o.slot)
  ORDER BY d.kind, o.slot;
```

### Family engagement backfill (#477)

The release that adds the durable Family engagement table is a schema and
grant change: with the [scripted upgrade](#scripted-upgrade) set
`STEWARDSHIP_SCHEMA_CHANGE=1`; the upgrade check reports `f` and step 4 runs
migration and then `database-grants` (or, by hand, run step 4's migration
then `database-grants`). Right after step 6, fill the table from
what Production retained, so the response funnel's "link followed" and "form
opened" counts start from go-live rather than from the upgrade:

```text
docker compose ... exec -T web pk-stewardship engagement-backfill --config WEB_CONFIG
```

It runs in the web container under the web database login, needs Production
mode and a current campaign, writes in batches of 50 Families, prints one
JSON line with the counts and records them in the System logs. It can be
repeated: a second run writes nothing but its log entry. Form progress before
the upgrade was never retained and is not reconstructed.

### Full refresh times (#465)

The release that lets Administrators list the ParishSoft full refresh times
is a schema change without a grant change: with the
[scripted upgrade](#scripted-upgrade) set `STEWARDSHIP_SCHEMA_CHANGE=1`; the
upgrade check reports `f` and step 4 runs migration
(`stewardship_source.0002_refresh_tick_times` replaces the refresh-tick guard
and refuses to commit unless the new body is installed) and then
`database-grants`, which changes nothing. No other step is needed: the
nightly refresh keeps its time until an Administrator lists more on the
ParishSoft integration page.

### Take a backup now (#530)

The release that adds Take a backup now's request record and request mode
is a schema and grant change: with the [scripted upgrade](#scripted-upgrade)
set `STEWARDSHIP_SCHEMA_CHANGE=1`; the upgrade check reports `f` and step 4
runs migration (`stewardship_jobs.0023_backup_request` installs frozen file
0062: the `stewardship_backup_request` table and its guard, and refuses to
commit unless both are installed as declared) and then `database-grants`,
which gives the web login its request reads and inserts and the backups
panel's size and version reads, and the backup login its request reads and
column updates. Before you start, check that no backup is running, scheduled
or requested (`docker ps --filter name=backup-worker` lists none). Then:

1. After step 6, install the five-minute request-mode cron line from the
   backup runbook's [nightly backup](stewardship-backup-runbook.md#the-nightly-backup)
   section on the host, next to the scheduled backup. Not before: the
   previous release has no `--request` option, so the line would fail
   every five minutes until the upgrade.
2. On System health, the Backups panel shows the last backup's size and
   version.

Rolling back: the previous image refuses the migrated database, so this is
fail forward, as the general policy is. If the catastrophic case restores
the pre-upgrade backup and redeploys the previous release, remove the
request-mode cron line first.

### Turn off debug logging (#530)

The release that adds the debug-off switch is a schema and grant change:
with the [scripted upgrade](#scripted-upgrade) set
`STEWARDSHIP_SCHEMA_CHANGE=1`; the upgrade check reports `f` and step 4 runs
migration (`stewardship_jobs.0028_debug_off_switch` installs frozen file
0078: the `stewardship_debug_off_switch` table, its guard and its two
functions, and refuses to commit unless all are installed as declared) and
then `database-grants`, which gives the web login its switch reads and
inserts, every service login the one-answer read of whether the switch is
set, and the admin-recovery login the clear. No other step is needed.

System health's **Turn off debug logging** sets the switch: every service
started with `PARISHKIT_DEBUG_LOGGING=1` turns its own debug logging off
within about a minute, without a restart, and the Debug logging panel says
who set it and when. The switch stays set, and the setting on the server
still says `1`, until you clear it. Only the server operator can clear it,
offline, from the admin-recovery profile. With every online service
stopped:

```sh
docker compose ... run --rm admin-recovery debug-off-clear --config RECOVERY_CONFIG
```

It prints `{"debug_off_cleared": true}` (or `false` when no switch was
set), and records `debug_logging_allowed` in System logs as the server
operator. Then start the services again: those whose setting is still on
log in debug form again. To remove debug logging for good,
recreate the services without the setting instead, as
[pre-launch fast deploys](#pre-launch-fast-deploys) describes.

### Accept a large ParishSoft change once (#530)

The release that adds System health's **Accept this change once** button is
a grant change without a schema change: the acceptance table and its guard
came with frozen file 0080. With the [scripted upgrade](#scripted-upgrade)
set `STEWARDSHIP_SCHEMA_CHANGE=1`; the upgrade check reports `f` and step 4
runs migration (nothing new) and then `database-grants`, which gives the web
login its reads and inserts of acceptances and its read of which task each
refused attempt ran (so accepting acknowledges that refusal's critical
problem). No other step is needed. An
Administrator then accepts a refused large change on System health, as
[Accepting a large ParishSoft change](stewardship-launch-runbooks.md#accepting-a-large-parishsoft-change)
describes; the `PARISHKIT_SOURCE_MAX_DROP_PERCENT` override stays as the
server operator's emergency path.

### Example Families of a refused large change (#530)

The release that adds the example Families to **Accept this change once**
has a schema change: frozen file 0085 creates the example table, its guard
and the function that says which examples may be shown. With the
[scripted upgrade](#scripted-upgrade) set `STEWARDSHIP_SCHEMA_CHANGE=1`;
step 4 runs `migration` and then `database-grants`, which gives the worker
its reads, inserts and deletes of examples and the web login its reads. No
other step is needed. Only refusals recorded after the upgrade have
examples; the preview of an earlier refusal says none are available.

The later release that adds **Allow debug logging again** (#1207) is also a
schema and grant change: with `STEWARDSHIP_SCHEMA_CHANGE=1`, step 4 runs
migration (`stewardship_jobs.0031_debug_allow` installs frozen file 0088,
which replaces the switch's guard and refuses to commit unless the new one
is installed) and then `database-grants`, which gives the web login its
column update on the switch's clear. In Testing an Administrator can then
clear the switch from System health; in Production the guard still refuses
every clear but this offline one.

### Counted refresh attempts (#2916)

The release that numbers a refresh's attempt on its Background task page
as the retry allowance counts it is a grant change without a schema change.
With the [scripted upgrade](#scripted-upgrade) set
`STEWARDSHIP_SCHEMA_CHANGE=1`; the upgrade check reports `f` and step 4 runs
migration (nothing new) and then `database-grants`, which gives the web
login its read of each refresh attempt's claim fence (beside the attempt's
id and task it already reads). No other step is needed.

### Preparing reminders ahead (BG-12)

The release that prepares bulk-send reminders before their due time
([#447](https://github.com/epiphany40223/parishkit/issues/447)) is a schema
change without a grant change: with the [scripted upgrade](#scripted-upgrade)
set `STEWARDSHIP_SCHEMA_CHANGE=1`; step 4 runs migration
(`stewardship_campaigns.0003_occurrence_prepare_ahead` replaces the
occurrence guard, so Family mail preparation may claim a Production
occurrence up to two hours before its due time, restores the guard's
`SECURITY DEFINER`, and refuses to commit unless both are installed) and
then `database-grants`, which changes nothing. No credential, code, link
token or token lookup changes. Deploy outside a reminder send and its lead
window (from two hours before the due time until the send has settled),
and only with the Administrator's approval.

Rolling back:

- **Fail forward.** A fault is fixed in a later release, as the general
  policy is; there is no corrective migration restoring the old guard
  condition. The previous image refuses the migrated database, so an image
  retarget alone is not possible.
- **Catastrophic case only:** restore the pre-upgrade backup and redeploy
  the previous release. This returns the old guard but loses every response
  and change since that backup.

The Administrator chose this on
[#447](https://github.com/epiphany40223/parishkit/issues/447#issuecomment-5988416157),
with turning the bulk send off as the immediate rollback before failing
forward. That step no longer exists: since
[#2520](https://github.com/epiphany40223/parishkit/issues/2520) the bulk
Family send is the only path and has no switch or quick stop, so a fault
in it is failed forward like any other.

### Family links in the Testing draft (#205)

The release with frozen migration 0212 makes the Testing draft's Family
links ([real credential
lifecycle](../specs/stewardship/architecture/spec.md#real-credential-lifecycle))
and is a schema and grant change: set `STEWARDSHIP_SCHEMA_CHANGE=1`.

1. Before it, stop any open go-live (**Stop go-live**) and wait until Check
   says when it stopped: its prepared links are then discarded. Testing data
   and a rehearsal do not matter. The scripted upgrade's step 1 refuses,
   with nothing stopped or changed, while a go-live is open or its link
   preparation is left; stop the go-live and run it again. If the migration
   itself refuses, the migrations before it may already have committed:
   restore the pre-upgrade backup with the previous release
   ([Rollback](#rollback)), stop the go-live there and upgrade again.
2. Right after it, run a full ParishSoft refresh, which makes the draft's
   links. Without it nothing breaks: the next refresh that promotes, or
   go-live's own, makes them.

If making the first links fails, the refresh still succeeds and the worker
logs `task_failed` at WARNING with the error's class; the next refresh tries
again, and the Prepare step's Check family links does not finish until it
succeeds. Once the draft has its links, a Testing refresh needs the public
token key to add a new Family's, as a Production one does: if the worker
has no public token key, or its keyring does not match the recorded
`token_public` inventory, every refresh of the draft fails until it does.
Any link or code that exists is never changed.

### Real Family codes and links in Testing (#205)

The release with frozen migration 0215 makes Testing use each Family's real
code and link and drops the rehearsal credential tables with their rows
([real credential
lifecycle](../specs/stewardship/architecture/spec.md#real-credential-lifecycle)).
It is a schema and grant change: set `STEWARDSHIP_SCHEMA_CHANGE=1`. No
Family's code or link changes.

1. Before it, stop any open go-live, as for the release before, and let
   Testing mail settle: no Testing Family email may be sending or "Not sure
   it arrived". Testing data and a rehearsal do not matter. The scripted
   upgrade's step 1 checks both before anything stops, and again once the
   background services have stopped; its step 2 checks once more once web
   has stopped. A refusal changes nothing, leaves the previous release
   running, names migration 0215 and says that "it could not be confirmed
   that no go-live is in progress and that no Testing email is still being
   sent or marked Not sure it arrived". Waiting does not settle a Not sure
   it arrived email, so an unattended nightly deploy fails the same way
   every night until someone settles it, in the Admin portal of the running
   release:
   - Stop go-live, if one is in progress, and wait until Check says it
     stopped.
   - On Sent mail, in Testing, open the **Not sure it arrived** view. For
     each email, look it up in the Google Workspace email log (a copy
     missing from the Sent folder shows nothing) and answer its "What
     did you find?"; if it was not sent, answer "Send it again?" No (an old
     Testing email cannot be sent again after the upgrade anyway). Where
     the bulk bar offers it, **Record as not sent** settles several at
     once. A Testing email in **Still sending** finishes by itself or
     becomes Not sure it arrived.

   Then run the upgrade again.
2. Testing codes (starting with `I`) and `test.` links in Testing email
   already sent stop working; testers use the Family's real code or link, or
   send themselves another test. Testing email not sent yet is cancelled:
   send it again if it is still needed, and an invitation or reminder that
   was waiting does not send for that rehearsal.
3. Testing mail needs the draft's Family links. If System health's "Why sends
   are waiting" says they are not made yet, run a full ParishSoft refresh.

A backup taken before this upgrade that holds a Testing email in one of those
two states cannot be restored straight into this release; restore it with its
own release, settle the mail there, then upgrade.

### Latest-data export removed (#3902)

The release with frozen migration 0271 removes the latest-data participation
export: its three tables with their rows, and the worker's right to create an
export. It is a schema and grant change: set `STEWARDSHIP_SCHEMA_CHANGE=1`.
Ordinary exports, their files and the old background tasks stay.

Nobody has been able to request such an export since release 1.42.0, so an
installation on 1.42.0 or later has nothing to do unless one is still
unfinished. Before upgrading from an older release:

1. Request no more latest-data exports, and let each one you have finish, or
   cancel it on its own page. A running release that no longer has that page
   can only let it finish.
2. If one failed, wait until four hours after the failure, or cancel it if
   the running release has its page.

If an export that failed or was cancelled had already started calculating,
the Response dashboard's figures and a report email for the same data may
wait after the upgrade until the next ParishSoft refresh that changes
anything, response or day.

Without these steps the migration refuses with "Migration 0271" and the number
of such exports. It changes nothing itself, but the migrations before it may already
have committed, and the site stays down. The scripted upgrade does not check
this beforehand. The message says which case it is:

- **Unfinished:** restore the pre-upgrade backup with the previous release
  ([Rollback](#rollback)), do the two steps there and upgrade again.
- **Failed less than four hours ago:** wait until four hours after the last
  failure and run the upgrade again. To have the site back sooner, restore
  as for an unfinished one.

A backup taken before this upgrade is restored with its own release, as
always; the next upgrade then removes the export again, under the same rule.
The previous release cannot run on the upgraded database: its worker and its
export pages need the removed tables.

### Worker connection limit (#339)

The release that runs ParishSoft source work on the worker's second process
raises the `pk_stewardship_worker` login's connection limit from four to six
(three per process: task, lease renewal and timeout log). Provisioning only
creates roles and never alters one, and both `database-grants` and worker
startup refuse a login whose limit differs from the release's, so a
deployment provisioned earlier needs one `ALTER ROLE` by the operator
superuser (`pk_stewardship_operator`, the login `database-roles` uses; the
migration owner cannot alter another role). Run it *before* this release's
`database-grants` step; the running worker is unaffected, because the limit
is checked only at startup:

```sh
docker compose -f COMPOSE_FILE -p PROJECT exec -T postgres \
  psql -U pk_stewardship_operator -d DATABASE -v ON_ERROR_STOP=1 <<'SQL'
BEGIN;
ALTER ROLE pk_stewardship_worker CONNECTION LIMIT 6;
DO $check$
BEGIN
    IF (SELECT rolconnlimit FROM pg_roles WHERE rolname = 'pk_stewardship_worker')
        IS DISTINCT FROM 6 THEN
        RAISE EXCEPTION 'pk_stewardship_worker connection limit is not 6';
    END IF;
END
$check$;
COMMIT;
SQL
```

`tools/stewardship-dev-deploy.sh` runs `database-grants` itself, so run the
command before the script. Rolling back to an earlier image needs the same
command with `4`, or its worker refuses to start. A fresh installation needs
neither.

While the new image starts, a refresh hint that the old scheduler queued on
the `general` queue can reach the new main worker process, which logs one
`Task type is unavailable to this isolated consumer` error and leaves the
task in PostgreSQL. It is harmless: the next scheduler sweep re-publishes the
task to the source queue.

What to watch after deploying it:

- `helper_timed_out` entries for `source_helper` in the operational log: a
  `WARNING` is a late source heartbeat (usually a slow promotion), an
  `ERROR` means the worker stopped the source process's container.
- The general queue still waits behind a long general task (a large export or
  fact rebuild); only source work moved. During the preparation of
  invitations or reminders it doesn't wait: the worker runs the other jobs
  [between the batches](../specs/stewardship/background-processing/spec.md#bulk-family-send).
  A promotion can also briefly wait
  for, or delay, a general task's short write transaction (#147).
- A hint delivered twice may be claimed by nobody the second time; the
  durable row decides, so this shows only as a skipped duplicate.
- The main process notices a source process that is alive but hung only
  through its heartbeat; one blocked outside a renewal or tick shows as the
  warnings above before it is stopped.
- A ParishSoft read helper started by the source process may outlive that
  process by up to its own deadline after a forced stop.
- The worker container uses roughly one more Python process's memory
  (about 150 to 250 MB); check `docker stats` on the 8 GB host.

### Mail dispatch connection limit

The release that runs two mail consumer processes in `mail-dispatch` raises
the `pk_stewardship_mail_dispatch` login's connection limit from four to six
(three per process), for the same reasons and with the same rules as the
[worker connection limit](#worker-connection-limit-339). Run this as the
operator superuser *before* the release's `database-grants` step, and as
close as possible before `mail-dispatch` is recreated. The running mail
worker is unaffected, but from this point until the recreate an old mail
container that restarts for any reason refuses to start (its image expects
four), so Family mail stops until the new one is up:

```sh
docker compose -f COMPOSE_FILE -p PROJECT exec -T postgres \
  psql -U pk_stewardship_operator -d DATABASE -v ON_ERROR_STOP=1 <<'SQL'
BEGIN;
ALTER ROLE pk_stewardship_mail_dispatch CONNECTION LIMIT 6;
DO $check$
BEGIN
    IF (SELECT rolconnlimit FROM pg_roles
        WHERE rolname = 'pk_stewardship_mail_dispatch') IS DISTINCT FROM 6 THEN
        RAISE EXCEPTION 'pk_stewardship_mail_dispatch connection limit is not 6';
    END IF;
END
$check$;
COMMIT;
SQL
```

Rolling back to an earlier image needs the same command with `4`, or its mail
worker refuses to start. A fresh installation needs neither. Falling back to
one mail consumer ([one command](stewardship-family-mail-dispatch.md#falling-back-to-one-mail-consumer))
needs no change to the limit.

What to watch after deploying it:

- `docker compose ... top mail-dispatch` lists two application processes
  (`runtime ... --queue mail` is the second), and up to two Family mail
  helpers while mail is going out.
- `helper_timed_out` entries for `mail_helper` with no `helper` field
  are the second process's: a `WARNING` is a late heartbeat, an `ERROR`
  means it was stopped or killed. Entries naming a `helper` (such as
  `family_delivery_worker`) are SMTP helper deadline kills, as before.
- The daily sending limit is shared through the database; a Google limit or
  outage pause may be logged once by each process.
- The container uses roughly one more Python process's memory (about 150 to
  250 MB), plus a second helper while sending.

### Connection limits (#2333)

The release after v1.28.0 sets every database login's connection limit to
what its service can open at once, 92 in all (the
[operations spec](../specs/stewardship/operations/spec.md#database-connection-limits)
has the table and the rule). At v1.28.0 they add up to 135, more than
`max_connections` (100). No migration changes and nothing is run by hand:

- Run the [scripted upgrade](#scripted-upgrade) with
  `STEWARDSHIP_SCHEMA_CHANGE=1`. The upgrade check answers `f`, because every
  login's limit differs from the release's.
- Step 4 runs `database-grants --limits-only` before the migration (the
  migration login checks its own limit when it starts), then the migration
  and `database-grants` as usual. A login that differs in anything but its
  limit is refused, as before. `tools/stewardship-dev-deploy.sh` and the
  [manual step 4](#upgrade) do the same.
- A server too small for the limits, or another login without a limit,
  stops step 1, before anything stops, with `connection_budget_exceeded`
  (with the total, `max_connections` and the reserved slots) or
  `unlimited_login` in the message. Nothing has changed then. Give the
  other login a limit, or a lower one (`ALTER ROLE … CONNECTION LIMIT`, as
  the operator). Lower only a login that isn't one of ParishKit's
  `pk_stewardship_*`: those count at the release's own limits. The message
  also offers to raise `max_connections`, but don't: it comes from the
  deployment YAML's `runtime_budget.database_connections`, which
  [an installed site can't change](../development/stewardship-deployment.md#changing-the-yaml-of-an-installed-site),
  and which overrides an `ALTER SYSTEM`. Then repeat the run. If no other
  login's limit can be lowered, stop and ask for help. Should step 4's
  `--limits-only` still refuse, the database is unchanged but the services
  stay stopped with the maintenance page up: repeat the run after fixing
  it, or roll back image-only.

Before the upgrade, check the server read-only (through `pk-inspect` or
`psql` as the operator):

```sql
SELECT current_setting('max_connections'),
       current_setting('superuser_reserved_connections'),
       current_setting('reserved_connections');
SELECT rolname, rolconnlimit FROM pg_roles
WHERE rolcanlogin AND NOT rolsuper ORDER BY rolname;
```

Expect 100, 3 and 0, and only `pk_stewardship_*` logins, each with a limit
(not -1). After the upgrade the second query shows the new limits: web 32,
download 4, worker and mail dispatch 6, backup 5, inspection 3, and 2 for
every other login.

An image-only rollback to v1.28.0 or earlier is refused by its upgrade check,
and its services would refuse the new limits. A restore does not bring the
old limits back either, because roles belong to the cluster: a
[database-restore rollback](#rollback), or `pk-restore` of a set taken
under v1.28.0 or earlier, would stop at its step 7, whose older
`database-grants --after-restore` refuses every login whose limit differs
("Existing database role differs from initial provisioning"). Before such a
rollback or restore, put the old limits back as the operator superuser:

```sh
docker compose -f COMPOSE_FILE -p PROJECT exec -T postgres \
  psql -U pk_stewardship_operator -d DATABASE -v ON_ERROR_STOP=1 <<'SQL'
BEGIN;
ALTER ROLE pk_stewardship_web CONNECTION LIMIT 44;
ALTER ROLE pk_stewardship_download CONNECTION LIMIT 8;
ALTER ROLE pk_stewardship_migration CONNECTION LIMIT 8;
ALTER ROLE pk_stewardship_bootstrap CONNECTION LIMIT 8;
ALTER ROLE pk_stewardship_admin_recovery CONNECTION LIMIT 8;
ALTER ROLE pk_stewardship_backup_worker CONNECTION LIMIT 8;
ALTER ROLE pk_stewardship_backup_uploader CONNECTION LIMIT 8;
DO $check$
BEGIN
    IF (SELECT sum(rolconnlimit) FROM pg_roles
        WHERE rolname LIKE 'pk\_stewardship\_%' AND NOT rolsuper) <> 135 THEN
        RAISE EXCEPTION 'the old connection limits do not add up to 135';
    END IF;
END
$check$;
COMMIT;
SQL
```

When step 4's `--limits-only` committed but no migration did (the
migration or a later command failed), this block is all the rollback
needs: the old image's upgrade check then answers `t` and an image-only
[scripted rollback](#scripted-rollback) works, with no restore. When a
migration committed, run the block before the database restore.

Run it right before the rollback, with nothing else in between. Once it
has run, the current release's services refuse to start (their own limit
differs), so if the rollback refuses before its step 3 and its exit trap
starts the current release again, the site stays down. The undo is the
forward fix: `run --rm database-provision database-grants --limits-only
--config PROVISION_CONFIG --confirm-deployment UUID` in the current image,
then start the services.

Under [fail forward](#rollback) this is needed only for a catastrophic
rollback.

### Restore lock table (#2625)

The first release after v1.37.0 (v1.38.0 or later; v1.37.0 does not have
it) renders `-c max_locks_per_transaction=512` in
the `postgres` command (the default is 64): a same-host restore's
one-transaction load holds a lock on every object it drops and recreates,
about 18,000, and overflows the default lock table with `out of shared
memory` (operations specification,
[database connection limits](../specs/stewardship/operations/spec.md#database-connection-limits)).
Nothing is run by hand. A flag on the command line takes effect only in a
recreated container, so the [scripted upgrade](#scripted-upgrade) to that
release, and a rollback past it, takes the full stop right after step 3,
as in [Database connection sources](#database-connection-sources-2111),
with the line `postgres runs a command other than the rendered one`; later
upgrades skip it. As there, it stops every container but `caddy` (which
serves the maintenance page), adds a minute or two, and waits for a cron
backup that still runs; the failure cases and their fixes are the same.
Afterwards, check it read-only as the operator:

```sql
SHOW max_locks_per_transaction;
```

Expect 512. A host whose `postgres` never went through that full stop
answers 64; `docker compose ... up --detach --wait postgres` recreates it
with the rendered command (the database restarts for a few seconds, and
the services reconnect). `pk-restore` refuses before anything stops while
it answers less than the rendered value.

### Text search extension (#765)

The release with migration file 0117 adds trigram indexes for the System
logs text search, which need PostgreSQL's `pg_trgm` extension. It ships
with the pinned PostgreSQL image, but creating an extension needs CREATE on
the database, which no service login holds, so the migration login cannot
install it: the operator superuser (`pk_stewardship_operator`) does. Without
it, the migration refuses with `permission denied to create extension
"pg_trgm"` and applies nothing.

- A fresh installation needs nothing: `database-roles` installs it.
- The [scripted upgrade](#scripted-upgrade), the local environment's deploy
  and `tools/stewardship-dev-deploy.sh` install it before every migration
  they run.
- A manual upgrade runs this in step 4, before `migration`:

```sh
docker compose -f COMPOSE_FILE -p PROJECT exec -T postgres \
  psql -U pk_stewardship_operator -d DATABASE -v ON_ERROR_STOP=1 \
  -c "CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public"
```

It is safe to repeat and changes nothing once installed. The extension
lives in the `public` schema, so a database restore (which empties and
reloads `public` from the dump) drops it and re-creates it with the dump, and
a restore of a set from before this release leaves it out. A rollback to an
earlier image after the migration ran is a database restore anyway (the
schema changed). Building the six indexes takes about half a minute at
2,000,000 entries per log, and about a second at Production's size in
October 2026, while nothing writes.

What to watch after deploying it: a System logs search for a word of three
or more letters or digits answers in milliseconds instead of reading every
entry in the date range; shorter words read the entries as before.

Each log write now also updates the four new indexes; at Production's rate (tens of thousands of audit events a month and about a hundred operational rows) this is negligible, and the only visible effect would be a rare insert that flushes a GIN index's pending list.

### Database inspection login (#2148)

The release that adds the SELECT-only inspection login,
`pk_stewardship_inspect`
([operations spec](../specs/stewardship/operations/spec.md#database-inspection-login)),
is a grant change with no migration. With the
[scripted upgrade](#scripted-upgrade), set `STEWARDSHIP_SCHEMA_CHANGE=1`:
the upgrade check reports `f` (the login is missing; it may instead fail
with `role "pk_stewardship_inspect" does not exist`, which the script treats
the same way), and step 4's
`database-grants` creates the login and grants it SELECT. By hand, run step
4's `database-grants`. No data, Family code or link changes. An
application-only [rollback](#rollback) stays possible: the previous image's
check does not look at this login, which stays in place and unused.

From then on, inspect Production with the wrapper on the host, never as the
operator:

```sh
tools/stewardship-ops/pk-inspect                            # interactive
tools/stewardship-ops/pk-inspect -c "SELECT count(*) FROM stewardship_outbox_message"
tools/stewardship-ops/pk-inspect -At -v ON_ERROR_STOP=1 -f - < query.sql
```

Run it in a root shell, or as a login that may use Docker, and first
`export PK_INSPECT_PROJECT=PROJECT`, unless the
[Compose project](#commands-and-generated-paths) is `stewardship`
(pk-local's is `parishkit-local`). Without a checkout,
[fetch it](stewardship-operator-scripts.md#settings-and-safety).

Every table write, every DDL except `ALTER ROLE` on itself, and `SET ROLE`
are refused, and so is any read of credential material
(`permission denied for table ...`). A restore of a backup set from before
this release leaves the login without grants until `database-grants` runs
again.

The login guards against mistakes; it is not a write boundary
([operations spec](../specs/stewardship/operations/spec.md#database-inspection-login)).
Run nothing as it beyond read-only checks. A session that lifts its
read-only default can still create large objects, `NOTIFY` and take
advisory locks, and any session can change the login's own password and
role settings, because PostgreSQL lets every login do that. `pk-inspect`
still starts every session read-only (it passes
`PGOPTIONS='-c default_transaction_read_only=on'`, after any `PGOPTIONS` you
set), even if the login's own read-only default was reset.

#### Clean-up when the inspection login owns objects

If a session as the login created a large object, the login now owns an
object, which every login is refused for. The next `database-grants` (and
`database-roles`) refuses, and the upgrade check answers a sentence instead
of `t` or `f` (the [scripted upgrade](#scripted-upgrade) then refuses in step
1, before anything stops, even with `STEWARDSHIP_SCHEMA_CHANGE=1`). Both name
what it owns, for example:

```text
The inspection login owns objects (large objects in database stewardship: 2). As the operator, in each named database, run: SELECT lo_unlink(oid) FROM pg_largeobject_metadata WHERE lomowner='pk_stewardship_inspect'::regrole; then repeat this step (deployment runbook, Clean-up when the inspection login owns objects).
```

To clean up, as the operator superuser:

1. List what it owns (read-only), in each database the sentence names
   (`DATABASE`; normally the deployment's configured database name):
   `docker compose -f COMPOSE_FILE -p PROJECT exec -T -e PGOPTIONS='-c default_transaction_read_only=on' postgres psql -U pk_stewardship_operator -d DATABASE -c "SELECT oid FROM pg_largeobject_metadata WHERE lomowner = 'pk_stewardship_inspect'::regrole"`.
   Nothing in the application uses large objects, so these are the stray
   session's.
2. Drop them, in a session that is not read-only:
   `docker compose -f COMPOSE_FILE -p PROJECT exec -T postgres psql -U pk_stewardship_operator -d DATABASE -v ON_ERROR_STOP=1 -c "SELECT lo_unlink(oid) FROM pg_largeobject_metadata WHERE lomowner = 'pk_stewardship_inspect'::regrole"`.
   This drops only the large objects the login owns.
3. Repeat the step that refused (`database-grants`, `database-roles`, or
   the upgrade check).

Do not use `DROP OWNED BY` or `REASSIGN OWNED BY` for this: `DROP OWNED BY`
also revokes the login's `CONNECT` and `USAGE`, which `database-grants` then
refuses rather than repairs, and `REASSIGN OWNED BY` keeps the stray objects,
only under another owner. If the sentence names any kind other than large
objects, the login has authority it should never have (it cannot create
anything else); stop and investigate instead of removing it.

#### Recreating the inspection login

When `database-roles` or `database-grants` refuses with `The existing
inspection login differs from initial provisioning`, the login differs in
something other than owned objects: for example a password or role setting a
session gave it with `ALTER ROLE`, or a change made as the operator. Find
out who changed what before going on. The login holds nothing the
application needs, so then recreate it, as the operator superuser, in the
deployment's database (the only one it can connect to):

1. Close any open `pk-inspect` sessions first: `DROP ROLE` does not end
   them. Then run, in one transaction (`-1`):
   `docker compose -f COMPOSE_FILE -p PROJECT exec -T postgres psql -U pk_stewardship_operator -d DATABASE -1 -v ON_ERROR_STOP=1 -c "DROP OWNED BY pk_stewardship_inspect" -c "DROP ROLE pk_stewardship_inspect"`.
   Here `DROP OWNED BY` is right: the role is dropped next, so the
   privileges it revokes do not matter. If `DROP ROLE` fails, the
   transaction rolls back and nothing changed; if it names objects in
   another database, the login reached a database it should not have: stop
   and investigate.
2. Run `database-grants`, as [upgrade](#upgrade) step 4 does. It creates the
   login and grants it exactly its reads.

### Refresh schedule modes (#1122)

The release that gives the ParishSoft refresh schedule editor Basic and
Advanced modes
([#1122](https://github.com/epiphany40223/parishkit/issues/1122)) has no
database migration and no grant change: the
[scripted upgrade](#scripted-upgrade) runs without
`STEWARDSHIP_SCHEMA_CHANGE`. It adds one optional ParishSoft setting,
`refresh_schedule_mode`, written the first time an Administrator saves a
changed refresh schedule.

After deploying, remove Production's stored quick updates: on the
ParishSoft integration page the schedule opens in Advanced with a note
about quick updates. Choose **Remove quick updates**, then Save, check that
the review lists "Quick updates removed", and Apply. (From the release that
removes quick updates,
[#1147](https://github.com/epiphany40223/parishkit/issues/1147), this step
is gone: the editor no longer shows stored quick rows or that action, and
nothing schedules them.)

Rolling back: until a schedule is saved on this release, the previous image
runs on the configuration unchanged. Once one is saved (removing the quick
updates included), the stored settings carry `refresh_schedule_mode`, which
the previous release's configuration check refuses, so an image-only
rollback is no longer possible: fail forward, as the general policy is, or
restore the pre-upgrade backup together with the previous release
([Rollback](#rollback)).

### Quick updates removed (#1147)

The release that removes quick updates
([#1147](https://github.com/epiphany40223/parishkit/issues/1147)) has no
database migration, no grant change and no configuration change. What to
expect after deploying: a quick update still queued at the upgrade runs
once without calling ParishSoft and waits for one full refresh, which
the worker requests at once; System health shows that full refresh
running, the connection line is unaffected, and the quick update's task
succeeds when the full refresh promotes (a few minutes). A stored schedule
with quick rules keeps them, ignored, until the next schedule change saved
on the ParishSoft page drops them.

## Rollback

Rolling back from a release after v1.28.0 to v1.28.0 or earlier, by image
or by database restore (including `pk-restore` of an older set), first
needs the old connection limits put back:
[Connection limits (#2333)](#connection-limits-2333). Roles belong to the
cluster, so a restore does not undo them.

Rolling back from a release that pins Valkey 9.2 to one that pins Valkey
9.1, on the same data directory, fails once 9.2 has rewritten its data
(an AOF rewrite or an RDB save): Valkey 9.2 writes RDB format 81, in the AOF
preamble and `dump.rdb`, and 9.1.4's strict RDB version check refuses it,
so `valkey` does not start. Before starting the rolled-back services, put
back a pre-upgrade copy of the deployment's `valkey` data directory, or
empty it; Valkey holds no authoritative data (#2450). The scripted rollback
refuses this move before anything stops;
[Service images](#service-images-3126) says how to make it, and what a
rollback does to `postgres`, `valkey` and `caddy` otherwise.

An application-only rollback is possible only when the new release changed
neither the schema nor any runtime grant. Every release that carries a
forward migration (the first was v1.2.0 with
`stewardship_campaigns.0002_family_engagement`, #477; then
`stewardship_source.0002_refresh_tick_times`, #465, and
`stewardship_campaigns.0003_occurrence_prepare_ahead`, #447) rules it out: the
previous image refuses a database whose applied migrations it does not know,
so roll back by database restore (below) or roll forward with a fix. For a
release that qualifies:
stop the online services, run `retarget-image` with the previous digest (in
that previous image), pull, put the previous release's static tree back
*in place*, as step 5 refreshes it (collect into an empty `cache/static.next`
in the previous image, empty `cache/static` and copy that in; a tree kept
aside can be another release's), because the running `caddy` has
`cache/static` bind-mounted; emptying it first matters, since a leftover
`.gz` copy would be served in place of its file. Then start, applying
step 6's rule to recreate
`caddy` when its loaded Caddyfile differs from the host file;
step 4 is not repeated. A grant the new release added is refused as
excessive by the previous release's services. If it came without a
migration, see [the way to take it back](#when-a-release-added-only-rights);
otherwise the database restore below is needed. A deployment field the new
release added makes the previous
release's `retarget-image` refuse the provisioning record the new release
wrote, and a deployment YAML that names that field is refused before the
record is read, by this rollback and by the database restore alike; the
error names no cause. So when the previous image's `retarget-image`
refuses, remove any field the previous release does not know from the
deployment YAML and put back the step 1 set's record, both as
[upgrade step 4](#upgrade) describes, and run it again; the database
restore below needs the same YAML change. When the release
changed the schema, an older image must never be pointed at the newer
database. First try to go on: repeating the upgrade loses nothing that was
recorded, while a restore loses every answer since the backup began.
`pk-restore` saves [a list of those answers](stewardship-answers-after-backup.md);
before a restore by hand, make it yourself. The
rollback is then a database restore from the backup taken
in upgrade step 1 (after a repeated run, the first run's step-1 set, whose
manifest's `image` names the previous release, never the repeat's
half-migrated one: see *Migrations that stopped partway* under
[Scripted upgrade](#scripted-upgrade)), following the launch scope's
[manual restore procedure](../plans/stewardship/v1-launch.md#manual-restore-for-v1-replaces-item-2)
and the [backup runbook](stewardship-backup-runbook.md#restore-for-real), and
it must include the image: with every online
service still stopped, after the database is restored and before anything
is started, run `retarget-image` back to the previous digest, or the new
image would start against the restored, older schema and refuse. The
restore procedure keeps the scheduler, worker and mail-dispatch services
stopped until an Administrator has compared the restored delivery state with
the mail provider's own logs; v1 cannot prevent a second copy of mail sent
after the backup, as its
[restore limitations](stewardship-backup-runbook.md#restore-limitations-in-v1)
explain.

Rolling back the release that adds the off-site uploader starts by
commenting out the uploader's cron line; the scripted rollback refuses while
it is installed (backup runbook,
[Rolling back the expand release](stewardship-backup-runbook.md#rolling-back-the-expand-release)).
Rolling back the contract release that follows it is always this
section's database restore plus a retarget to the expand release (backup
runbook,
[Rolling back the contract release](stewardship-backup-runbook.md#rolling-back-the-contract-release)).

### When a release added only rights

A release can let a database login read or write one more column, or run one
more of the database's functions, without a migration. The release before
refuses a right that it does not know, so the
[scripted rollback](#scripted-rollback) says "The schema or a grant differs"
and "rollback is not possible". It does not name the right; step 3 finds it. You
can take such a right back by hand. That loses no answer; a restore does.
*Tested on a database, not yet needed on a server.*

**If the update failed, first repeat it.** That loses nothing and usually works once the cause
is gone: `sudo parishkit-stewardship-update --resume` on a server with the
updater, else the same upgrade command with `STEWARDSHIP_SCHEMA_CHANGE=1`. If
that fails too, do steps 1 to 3 before any rollback.

1. **Make sure that nothing else changes the site.** On a server with the
   updater, do step 1 of [its numbered steps](#on-a-server-with-the-updater).
   On every server, `docker ps` must show no container with `-upgrade-`,
   `-rollback-` or `run` in its name. Work in a root shell (`sudo -i`).
2. **Find the two releases.**
   [Which release to go back to](#which-release-to-go-back-to) gives
   `NEW_DIGEST` and `PREVIOUS_DIGEST`. For each, this prints its version:

   ```sh
   docker run --rm --pull never --network none IMAGE@sha256:DIGEST --version
   ```

3. **See what the new release added,** on any computer with `git`. Put the two
   versions in place of `OLD` and `NEW`:

   ```sh
   git clone https://github.com/epiphany40223/parishkit.git
   cd parishkit
   git diff --stat stewardship-vOLD stewardship-vNEW -- 'src/parishkit/stewardship/*migrations/*'
   git diff -U0 stewardship-vOLD stewardship-vNEW -- tests/stewardship/fixtures/runtime-grants.txt
   ```

   The first `git diff` must print nothing: a file there is a migration, so
   stop. In the second, look at the lines that start with `+pk_` or `-pk_`:

   - **None:** no right is in the way. Run the rollback as usual.
   - **Only lines like these,** with `+` and `column` or `function`: go on.
     They are only examples of the form. The release after v1.61.0 added the
     first one but also has migrations (0301 and later), so these steps do not
     fit that release; the second shows the form of a function's:

     ```text
     +pk_stewardship_worker column stewardship_submission.entered_by_id SELECT
     +LOGIN function NAME(TYPES) EXECUTE
     ```

     With `function`, never run the rollback before step 5: a release up to
     v1.61.0 does not see an added right to run a function, so the rollback goes
     on, and its services then do not start.
   - **Any line with `-` or `table`, or with another login than
     `pk_stewardship_web`, `_worker`, `_mail_dispatch` or `_scheduler`:**
     these steps do not fit, so stop. One exception: go on with a `function`
     line of `pk_stewardship_bootstrap` or `pk_stewardship_admin_recovery`,
     which no running service uses. If you stop and any line has `function`,
     do not run the rollback either.

4. **Stop the services,** all four whatever the login. This usually takes some
   minutes, at most half an hour. From here the site is down, and stays down if
   a later step fails.

   ```sh
   docker compose -f COMPOSE_FILE -p PROJECT stop web worker mail-dispatch scheduler
   docker compose -f COMPOSE_FILE -p PROJECT ps --services --status running --status restarting
   ```

   The second command must name `postgres` and none of those four. Without
   `postgres`, take nothing back: see [Service images](#service-images-3126).
5. **Take the rights back,** as the database's operator. The first command
   prints `DATABASE`. The second takes back the right of the example. For
   `+LOGIN column TABLE.COLUMN RIGHT` write
   `REVOKE RIGHT (COLUMN) ON public.TABLE FROM LOGIN;`, one for each added line
   and for nothing else, all between the quotes:

   ```sh
   jq -r .deployment.postgres.name RUNTIME_ROOT/config/services/web.yaml
   docker compose -f COMPOSE_FILE -p PROJECT exec -T postgres psql -U pk_stewardship_operator -d DATABASE -1 -v ON_ERROR_STOP=1 -c "REVOKE SELECT (entered_by_id) ON public.stewardship_submission FROM pk_stewardship_worker;"
   ```

   For each added `+LOGIN function NAME(TYPES) EXECUTE`, and for no other
   function, run these two, one after the other. Copy `LOGIN` and `NAME(TYPES)`
   from the line, with everything between the brackets, since two functions can
   have the same name:

   ```sh
   docker compose -f COMPOSE_FILE -p PROJECT exec -T postgres psql -U pk_stewardship_operator -d DATABASE -1 -v ON_ERROR_STOP=1 -c "REVOKE EXECUTE ON FUNCTION public.NAME(TYPES) FROM LOGIN;"
   docker compose -f COMPOSE_FILE -p PROJECT exec -T postgres psql -U pk_stewardship_operator -d DATABASE -At -v ON_ERROR_STOP=1 -c "SELECT has_function_privilege('LOGIN', 'public.NAME(TYPES)', 'EXECUTE');"
   ```

   Each `REVOKE` must print `REVOKE` and no `ERROR`. After an error that command
   took nothing back: correct it and run it again. `REVOKE` is also printed if
   the login never had the right, so the last command looks whether it is gone.
   It must print `f`. If it prints `t`, compare the login and the function with
   the added line; if they are the same, stop. Start no service by hand now.
6. **Run the [scripted rollback](#scripted-rollback)** to `PREVIOUS_DIGEST`.
   It must say `advisory answer: t`, and at its end
   `all N online services healthy`. Otherwise do what its last lines say.
7. On a server with the updater, go on with step 4 ("After a rollback") of
   [its numbered steps](#on-a-server-with-the-updater).

The rights that you took back need no more work: the next update to a release
that has them grants them again. The updater does that by itself; the upgrade
command needs `STEWARDSHIP_SCHEMA_CHANGE=1`.

**When to stop.** If step 3 or 5 says so, or step 6 says "rollback is not possible"
again, take back nothing more. In step 6, first see whether what it says about
connection limits fits. Then repeat the update once more: it also grants the
rights again. If it fails, restore the backup from before the update, as
[Rollback](#rollback) and, on a server with the updater, its step 2 say.

### On a server with the updater

Some servers have the updater, others don't. Look with
`sudo ls /var/lib/parishkit-stewardship`: if that directory is missing, or
holds none of `state.json`, `changing` and `handoff`, skip this section. The
scripts do nothing differently there. An upgrade makes the directory with one
empty directory in it, `status`, where an updater would report to Admin Home;
without one, Home says that automatic updates are not set up.

On a server that has one of those files, use the scripts, never the manual
steps above, which take no lock
([HT-R-033](../specs/host-tooling/spec.md#host-state-and-locks)), but for
[taking back an added right](#when-a-release-added-only-rights). (Only when
`pk-restore` can't run is a restore done by hand, and the backup runbook's
[Restore for real](stewardship-backup-runbook.md#restore-for-real) then says
what to do about the updater first.) The
updater starts by itself only while its timer is on, and then does what
[the update policy](#the-update-policy) says. Putting the updater in place
by hand does not turn its timer on. (The installer turns it on itself, and a
repair turns a timer that was off back on.)

**To update by hand,** run `sudo parishkit-stewardship-update --now` (with
`--to stewardship-vX.Y.Z` for a release other than the newest that fits). It
may take an hour or more, with the site down for part of it. Keep the session
open (use `tmux`): stopped with Ctrl-C while the upgrade runs, it leaves the
site for a person. It ends in one of these ways:

- **Refused, deferred or abandoned:** the old release runs as before, and the
  last lines say why. Run it again once the cause is gone. If they, or the
  upgrade's log that they name, say `deployment YAML changed`, put the old
  values back first, as
  [Changing the YAML](../development/stewardship-deployment.md#changing-the-yaml-of-an-installed-site)
  says. If they say that the database differs, see
  **When the database differs from its release** below.
- **Nothing to do:** no newer release is published, or none newer than one
  that failed here; the lines before then name the failed one.
- **Done:** the new release runs.
- **Failed, and rolled back** ("Rolled back to stewardship-vX.Y.Z", then
  "Nothing needs doing now"): the old release runs again. The updater goes back
  by itself only when the update failed with the site down, before it began
  to change the database and before the new release sent mail or ran a task.
  That makes a new backup first, so the site stays down that much longer. It
  tries that backup's off-site copy for ten minutes at most, then goes on
  without it. The last lines then say "Going back went on without an
  off-site copy of its own new backup". The backup from the start of the update is, and
  the [uploader's cron line](stewardship-backup-runbook.md#the-uploaders-cron-line)
  copies the new one once the internet works: check on System health that it
  did. Follow it in the newest
  `/var/log/stewardship-rollback-*.log`; the newest
  `/var/log/stewardship-upgrade-*.log` says why the update failed. The
  Administrators are told once. The failed release is not tried again by
  itself: wait for a newer one or, once the cause is gone, run
  `sudo parishkit-stewardship-update --now --to stewardship-vX.Y.Z`.
  Unlike a rollback by hand, this keeps how long an export can be downloaded
  and the bulk send batch. Only if the rollback's log says that one of them
  "is not kept" could it not be read: it is then 60 minutes, or 20, unless the
  deployment YAML sets it, and later updates do not bring it back. The failed
  update's log has the old values:
  `sudo sh -c 'grep "keeping it" /var/log/stewardship-upgrade-*.log'` (only
  that log's lines count; a setting without one had the default). If the site
  had another, write it in the YAML, under `deployment:`, as
  `export_download_window_minutes` or `bulk_send_batch`. The next update uses
  it.
- **Failed:** the site is held for a person, and every later update is
  refused. The last lines name the transcript to read and what to run next.
  If they say that going back was begun but did not finish, two transcripts
  count: the rollback's and the update's. If they say that the newest backup is
  not off-site yet, going back went on without that copy, and failed for
  another reason. A `--resume` and a rollback by hand still need the internet:
  if that is bad and will not be back soon, see
  [A site that is down while the internet is bad](#a-site-that-is-down-while-the-internet-is-bad).
  If the rollback's log says that a setting "is not kept", a `--resume` does
  not bring it back either: see **Failed, and rolled back** above.
  Read it, then do one of these. (To find those lines again later:
  `sudo grep -A 20 "What to do next" /var/log/parishkit/stewardship-update.log`;
  the last ones shown count. But if a `--resume` was begun after them, they
  no longer hold: read the log's last lines instead, and go on with the
  change or go back, as below.)

  If the transcript says "image retarget refused" and "keep the recorded
  deployment inputs", the deployment YAML was probably changed since the site
  was installed. (From this release on, an update finds that before it stops
  the site, unless the YAML was changed while it ran.) Going on and going back
  both need the old values: put them back, as
  [Changing the YAML](../development/stewardship-deployment.md#changing-the-yaml-of-an-installed-site)
  says, then **Go on with the change**.
  - **Start the services again,** only if "What to do next" gives "The
    shortest way back" (or one of the two texts below), and no `--resume`,
    restore, rollback or upgrade by hand was begun since. The update had then
    only stopped services and changed nothing, but could not start them all
    again (because the disk was full, for example):
    1. Put right what failed, such as the full disk.
    2. Wait until `sudo docker ps` shows no one-off container of the
       project, as **Go back** below says.
    3. Run the `sudo /usr/bin/docker compose … up …` command that the
       message gives. It starts every service of the site, the scheduler
       too, and also one that was stopped before the update. If one was
       stopped on purpose, mail-dispatch above all, decide about it first.
    4. Run `sudo parishkit-stewardship-update --record-running`. It checks
       that the site serves as before, and ends the hold.

    If the last lines say "The release before runs again, but its scheduler
    did not start", do steps 1 and 2, run the command they give, which starts
    the scheduler alone, then step 4. If they say that going back "had
    finished, but its last steps were not recorded", do step 1, then step 4.

    The newer release stays marked as failed here, so the timer does not
    install it. Install it with
    `sudo parishkit-stewardship-update --now --to stewardship-vX.Y.Z`.

    If "What to do next" gives no such command, do not start the services by
    guess, the scheduler above all: they may be stopped on purpose. A later
    run that finds an update cut short gives none, since it did not see how
    the site was left. It names `--record-running`, which says what does not
    run and starts nothing.
  - **Go on with the change,** once its cause is gone:
    `sudo parishkit-stewardship-update --resume` runs the upgrade again to
    the same release, and `--resume --to stewardship-vX.Y.Z` to a newer
    release that carries a fix. It ends in the same ways as `--now`, and
    waits for a send in progress as `--now` does; a failure leaves the site
    held again. One that is cut short starts nothing again by itself, so the
    site may be down, and says "This try changed nothing more" if it had only
    stopped services. Start nothing by hand then: run it again, or go back.
    It refuses, changing nothing, if another release runs than
    the one the change went from or to. It needs the internet: if that is
    bad while the site is down, see
    [A site that is down while the internet is bad](#a-site-that-is-down-while-the-internet-is-bad).
    If only the last checks had failed, and what the upgrade left is still in
    place, `--resume` makes those checks again and then starts the scheduler,
    with the site up throughout. It says so
    ("only those checks are made again"), or why it runs the whole upgrade
    instead ("The last checks alone are not enough"). If the checks fail
    again, nothing was changed: mend what the transcript names, then
    `--resume` again. If they keep failing with nothing left to mend, have
    the whole upgrade run again, with the site down for part of it, by
    naming the same release: `--resume --to stewardship-vX.Y.Z`.
    Once such a run has started the scheduler, even if it then failed or was
    stopped, the next `--resume` is a whole one, with downtime. If the site
    serves, `--record-running` records the release without it.
  - **Go back,** only if going on doesn't work: `--resume` loses nothing that
    was recorded. If the update changed the database, going back takes a
    restore, which loses every answer submitted since the update's backup
    began, or, if it added only rights and no migration,
    [taking them back](#when-a-release-added-only-rights), which
    loses none. Wait until `sudo docker ps` shows no one-off container of
    the project (one named `PROJECT-upgrade-…` or `PROJECT-rollback-…`, or
    with `run` in its name), since one may still be working. Then follow steps 1 to 6, with the
    [scripted rollback](#scripted-rollback) at step 2.
- **Stopped part-way** (Ctrl-C, a dropped session, the updater stopped, or
  the server restarted): the upgrade is stopped too, and given up to an hour
  to clean up first. Let the command end. If the session dropped, wait until
  `sudo fuser -v /run/parishkit-server.lock` names no process. Then read the
  update log's last lines: `sudo tail -n 40 /var/log/parishkit/stewardship-update.log`.
  - **"Nothing was changed"** or **"Nothing past the point of no return
    changed":** the old release runs, but what the run stopped (the
    scheduler at least) is stopped still, so the site may be down until it
    is started. The next `sudo parishkit-stewardship-update --now` starts it
    again before anything else, then goes on with the update;
    `sudo parishkit-stewardship-update --record-running` starts it now,
    without updating.
  - **"This try changed nothing more"** (after a `--resume`): services may
    be stopped still, so the site may be down. Do not start them by hand: an
    earlier try may have changed the database, on which the old release must
    not run. Run `sudo parishkit-stewardship-update --resume` again, or do
    as **Go back** above says.
  - **"What to do next":** as **Failed**, also when it goes on to say that
    nothing was changed. The change's record is marked failed, so `--resume`
    and the scripts take it.
  - **None of these:** the run stopped before the upgrade began, or the
    server lost power or restarted during it. The scheduler may be stopped,
    or the whole site. The next run, or `--record-running`, starts again what
    was stopped, as above, or says that the update failed: then do as
    **Failed** says. With the timer off nothing does this by itself, so run
    one of the two now. After a `--resume`, neither does: start nothing by
    hand, and run `sudo parishkit-stewardship-update --resume` again (after
    `Interrupted at recheck` the new release usually serves meanwhile).

1. **Keep the updater from starting by itself.** Otherwise its timer could
   update the site between the steps below, or after a tool that failed
   part-way.
   1. See whether the timer is on:
      `systemctl is-enabled parishkit-stewardship-update.timer`. Write the
      answer down, since step 6 needs it. If you do these steps again, keep
      the first answer: after the next command it is always `disabled`.
      - `enabled` (the timer is on) or `disabled` (it is off): go on.
      - `not-found`, or a message that there is no such file: this server
        has no timer. Go on with step 2, and leave out step 6.
   2. Turn it off:
      `sudo systemctl disable --now parishkit-stewardship-update.timer`. It
      stays off when the server restarts. The command says that it removed a
      link, or nothing.
   3. Check: `systemctl is-active parishkit-stewardship-update.timer` must
      say `inactive`. If it does not, repeat the command before.
   4. An update that the timer has already started goes on. Look for one:
      `systemctl is-active parishkit-stewardship-update.service`.
      - `inactive` or `failed`: the timer's run has ended. (`failed` means
        that it was refused or went wrong.)
      - `activating` or `deactivating`: it still runs. Do not stop it. Ask
        again every few minutes until the answer is one of the two above. An
        update often takes an hour or more. The updater itself ends one that
        hangs, but that can take a day or more.
   5. See how far the run is, or how it ended:
      `sudo tail -n 40 /var/log/parishkit/stewardship-update.log`. Once it has
      ended, and if it installed an update, or one failed or was cut short:
      1. Wait until `sudo docker ps` shows no one-off container, as
         **Failed** above says: one can outlast its run.
      2. The site is not as it was, so decide again whether to go back. If
         you do not, do as **Failed** or **Stopped part-way** above says if
         the update did not finish, then go to step 6.
2. **Run the [scripted rollback](#scripted-rollback) or
   [`pk-restore`](stewardship-backup-runbook.md#scripted-same-host-restore).**
   (On a site that the installer made, there is usually no checkout: the
   rollback then runs [on the server itself](#without-a-checkout).)
   Try the rollback first: it loses no answer, and refuses where only a restore
   will do. But if the update may have added rights and no migration, first do
   [the steps for that](#when-a-release-added-only-rights).
   `pk-restore run` saves
   [the list of the answers it loses](stewardship-answers-after-backup.md) and
   names the file at its end.
   If one refuses, see below. If it fails later, do what its last lines say.
   If it was killed outright, the Docker call it was waiting for goes on, up
   to its time limit, and keeps the locks: until it has ended, a repeat and
   an update refuse. Let it finish; do not kill it too. Then repeat, once
   `docker ps` shows no one-off container of it, since one can outlast that
   limit
   ([A one-off container that does not end](#a-one-off-container-that-does-not-end)).
3. **After a restore,** settle and release the Restore review (backup
   runbook, step 8). Then give the office the list of step 2: it
   [asks those Families to submit again](stewardship-answers-after-backup.md#after-the-restore).
4. **After a rollback,** step 5 leaves the release you left marked failed
   (as `rolled back from`, or as `failed, then rolled back from` if its
   update did not finish; a mark that the failed update left stays), so the
   updater installs it again only when it is named with `--to`.
5. **Record the release that runs:**
   `sudo parishkit-stewardship-update --record-running`. Before it records
   anything it checks that the site serves as that release: one healthy
   container each of `web`, `worker`, `mail-dispatch` and the scheduler, of
   that release's image, and, after an update whose migrations began, the
   database as that release expects. If it does not, nothing changes and
   its last lines say why. They name every service that has no running
   container, and say where to read what to do: in the last lines of the
   restore, rollback or upgrade by hand that stopped it, or else of the
   failed update. It starts nothing itself and gives no command that does,
   since a service may be stopped on purpose (after a restore, until the
   Restore review is released). Then it asks this server for the site's
   sign-in page over HTTPS, trying again for up to a minute and a half. If
   that fails, it prints a line that starts with `Warning:` and records the
   release all the same: open the site in a browser, and mend what the line
   names. Last, it removes a failed change's record.
   After a rollback, go on to the release with the fix once there is one:
   `sudo parishkit-stewardship-update --now --to stewardship-vX.Y.Z`. If
   that is refused at `prune`, the release you went back to may be too old
   for it: see **"prune: removing old release images failed"** below.
6. **Let the updater start by itself again,** only if the answer you wrote
   down in step 1 was `enabled`. Do it once step 5 has worked, or, if you
   decided not to go back, once the site works. If the answer was `disabled`,
   leave the timer off: turning it on would start automatic updates on a
   server where nobody had.
   1. Turn it on:
      `sudo systemctl enable --now parishkit-stewardship-update.timer`. It
      says that it created a link.
   2. Check: `systemctl is-active parishkit-stewardship-update.timer` must
      say `active`. If it does not,
      `systemctl status --no-pager parishkit-stewardship-update.timer` says
      why.

   The updater then starts at every quarter hour, and does what
   [the update policy](#the-update-policy) lets it do. On a new server, write
   that policy before you turn the timer on: it is not in a backup.

**To compare the database with its release,** run
`sudo parishkit-stewardship-update --check-schema`. It reads how the database
is built (its tables, columns, functions and rights, never what is in them)
with the image of the release that runs, and compares that with what the
release published. It covers Stewardship's own tables and functions, not
Django's, nor the database logins' own settings. It changes nothing, and the
site may stay up. While it runs (usually well under a minute), an update or
another command that takes the site's locks is refused. It ends in one of
these ways:

- **"The database matches stewardship-vX.Y.Z"** (exit status 0).
- **"The database differs from stewardship-vX.Y.Z"** (exit status 3): the
  lines before it name each difference, up to 50. If the message says to
  finish an update first, do that, change nothing in the database, and then run
  this again. Otherwise go on as **When the database differs from its release**
  below says.
- **"Not compared: …"** (exit status 1): the reason follows, such as
  GitHub not answering or Docker not running. Put it right and run it again. A
  release older than 1.53.0 cannot be compared.

Every update makes the same comparison twice, with the old release before the
change and with the new one once the update is done, and logs the result in
`/var/log/parishkit/stewardship-update.log`. A `--resume` that makes only the
last checks again compares once, when it is done. Each may take some minutes
when GitHub or Docker does not answer.

- **Before the change,** a difference refuses the update, by hand or by the
  timer. A comparison that could not be made ("not compared: …") does not.
  Nor does a difference refuse a `--resume`, since an update cut off in the
  middle may leave the database between two releases.
- **After the change,** a difference is only reported for now ("The update is
  done: for now this is only reported"). While it lasts, the next update is
  refused before anything stops, so deal with it now, as below. Stopping the
  updater during this comparison leaves the update done.

**When the database differs from its release,** the update is refused before
anything stops, and the site runs as before. The update log names each
difference (up to 50), then says "The database against stewardship-vX.Y.Z's
fingerprint: … named in the update log" and "The update is refused before
anything stopped". `--check` does not compare the database, so it does not say
this beforehand; `--check-schema` does. The timer tries again at each update
time, and is refused until the two match or a release accepts the difference.

1. Ask whether somebody at your site changed the database by hand: an index,
   a table's options, or a right on Stewardship's tables for a login of your
   own (for monitoring, say). No release will accept that. Have the person who
   made the change undo exactly that change, and nothing else.
2. If a step of this guide that ends with `database-grants` was left half done
   (such as [recreating the inspection
   login](#recreating-the-inspection-login), or a restore by hand), finish it:
   it puts the missing rights back.
3. After step 1 or 2, run `--check-schema` again. If it matches, you are done.
4. Report only what nobody made, at the address that the message gives, and do
   not change it yourself. That page is public: look first, and leave out any
   name that a person at your parish made. Add the version of PostgreSQL that
   runs, which
   `docker compose -f COMPOSE_FILE -p PROJECT exec -T postgres postgres --version`
   prints: another version than the release brings, as some rollbacks leave,
   may describe the same object in other words.
5. Wait for a newer release that accepts or repairs the difference. The site
   gets no other update meanwhile, security fixes included.
6. If an update cannot wait, a person can make it although the database
   differs: run the command at the end of the message,
   `sudo parishkit-stewardship-update --now --to stewardship-vX.Y.Z --despite-schema`,
   which names the release that was refused. The update makes its backup
   first, as always. This holds for that one run, and the timer never does it.
   If a migration then fails on the difference, the site is down until a person
   acts, as **Failed** above says.

**A timer left off is noticed.** Once no check for updates has worked for
three days, or ten if the policy checks weekly, Admin Home says so, and an
alert goes to the Administrators. A `--now` that works counts as a check;
`--check` and `--record-running` do not. So where the timer is off on
purpose, expect that alert unless somebody runs `--now` at least that often.
If the policy had `check` false when the updater last ran, no alert comes:
only the time beside "turned off" on Home shows that the timer has stopped.
With the timer off, Home may still say that the server tries again by itself:
it does not. Turning off **Check for new releases** on the Updates page does
not change that at once, since only a run of the updater reads the settings,
and a `--now` run for that would also install a newer release if there is one.

**After a rollback, once step 5 has recorded it, Home says so,** until the
release you left or a newer one runs. If that release worked and you went back
on purpose, Home and System health say which version a person went back from.
No alert comes, and an open alert that the server could not update is closed.
If its update had failed, Home says which update failed, and at most one more
alert tells of it. The release you went back to decides what is said: one that
does not yet tell the two apart says in both cases that the update failed, and
alerts once. After a rollback on purpose, nothing is wrong then.

Until a release newer than the one you left is published, every check finds
nothing to install, and so does a plain `--now`: it ends with "nothing to do",
and the update log says that the release you left "is not installed by itself
on this server and nothing newer than it is published". These checks count as
checks that worked, so the alert above about missing checks does not come.
Wait for the newer release, or, once the cause is gone, try the one you left
again with the command that the log gives. If that release has been withdrawn,
the log says so instead, and it cannot be tried again.

**When an update leaves the site held, or down,** the server itself emails
the Administrators at once, and Slack where that is set up, also when a person
ran the update. It needs Docker, PostgreSQL and the mail provider, but not the
site. Each trouble is told once. If nobody could be told, a later run of the
updater tries again, at most once an hour; the other release's image, when
the first did not tell, at the next run. The update log says what became of
each try: `sudo grep notify /var/log/parishkit/stewardship-update.log`.

- **"Nobody is known to have been told":** tell the Administrators yourself,
  then read the lines before it, which hold the command's own words. "Docker
  is not known to run" means that nothing is sent until Docker runs again.
  When both releases are too old to have the command, or refused it, nothing
  is tried again. A line about `notice.json` that "was not written" means a
  full disk: every run then tries again, not once an hour.
- **"no Slack message goes":** only email was sent.
- **A tool or `--resume` that "gave up" on the server lock** may be waiting
  for a try, which holds it for up to five minutes: repeat it a few minutes
  later.
- **Nothing to do:** the updater's `notice.json` in its state directory and
  its two files in `/run` (`parishkit-stewardship-notice*.json`) are its own.
  Leave them.

When a tool refuses because of the updater, it has changed nothing:

- **"gave up" on a lock:** an update, or another of these tools, is running,
  or the last call of one that was killed. See it with `sudo fuser -v` and
  the lock the message names (a killed tool's call shows as `timeout`
  (`gnutimeout` on Ubuntu 26.04), sometimes with the tool itself beside it),
  let it finish, and repeat. Never delete a lock file.
- **"is not marked failed":** an update was cut short. Run
  `sudo parishkit-stewardship-update --now`, or `--record-running` to settle
  it without updating. Either starts again what the cut-short run stopped
  and undoes the change, or marks it failed and refuses, and `--now` may then
  go on and install the update. Then repeat. If it was marked failed, see the
  next point.
- **"is marked failed"** (from the updater): an update failed or was
  stopped part-way, and the site is held. Read the update log's last lines,
  as **Stopped part-way** above says, and do as **Failed** says.
- **"missing, damaged or not root's alone":** the updater's files cannot say
  whether an update is unfinished. Set them aside:
  1. See that no update runs: `sudo fuser -v /run/parishkit-server.lock`
     names no process.
  2. Note which release the last update was going to, and how far it got:
     `sudo tail -n 40 /var/log/parishkit/stewardship-update.log`.
  3. `sudo mkdir -m 700 /root/updater-state`
  4. `sudo mv /var/lib/parishkit-stewardship/state.json /root/updater-state/`,
     and the same for `changing` and `handoff`, each if it is there. Keep
     them: they hold the install ID and which release failed.
  5. Repeat the tool. It now takes the server for one without the updater:
     it takes none of its locks, and its last lines do not name step 5.
  6. Step 5 then needs the runtime root (`/opt/parishkit`, unless yours
     differs) and the deployment YAML's path as well:
     `sudo parishkit-stewardship-update --record-running --root ROOT --yaml YAML`.
     *(Later release: this release's `--record-running` refuses a server
     without `state.json`, as every update does. So skip steps 5 and 6, and
     turn the timer off as step 1 says if it is on. Until a release that can
     do this step, the updater installs nothing.)*
- **"could not update itself to stewardship-vX.Y.Z":** before it installs
  a newer release, the updater installs that release's own updater and
  hands the update over to it, and that failed. Nothing was stopped, the
  site runs the release it ran (in a `--resume`, it stays held, as the
  failed update left it), and the old updater is back in place. The next
  run tries again. If every run fails the same way, install the new
  updater by hand, which changes nothing else:
  1. Verify the release's image's build provenance as step 1 of
     [Upgrade](#upgrade) does, and pull it: `sudo docker pull NEW_DIGEST`.
  2. Copy its updater out:
     `sudo docker create --name pk-updater NEW_DIGEST`, then
     `sudo docker cp pk-updater:/usr/local/share/parishkit-stewardship/host/parishkit-stewardship-update /root/parishkit-stewardship-update`
     and `sudo docker rm pk-updater`.
  3. `sudo /usr/bin/python3 -IS /root/parishkit-stewardship-update --install-self`.
     It refuses, changing nothing, unless the release's own verified
     record names exactly that file, and its release is no older than the
     installed updater's (read from the installed file itself). Otherwise
     it puts itself in place of the installed updater (keeping that one
     beside it, with `.previous` after its name), with its systemd units,
     and removes the `handoff` record. Its own refusals are listed below.
  4. `sudo rm /root/parishkit-stewardship-update`, then
     `sudo parishkit-stewardship-update --now`.
- **"prune: removing old release images failed",** and the newest
  `/var/log/stewardship-prune-*.log` says "waiting for the updater's lock":
  the release that runs, or the updater, is older than the fix that lets an
  update run its own image clean-up
  ([#3828](https://github.com/epiphany40223/parishkit/issues/3828)). Nothing
  was stopped, and every update is refused the same way. Move once to a
  release with the fix:
  1. Go to the numbered steps above that begin with **"Keep the updater
     from starting by itself"**, and do its steps 1, 2 and 5. At step 2, run
     the [scripted upgrade](#scripted-upgrade) to that release, with
     `STEWARDSHIP_BESIDE_UPDATER=1` set for that one command. Steps 3 and 4
     are for a restore and a rollback: leave them out.
  2. Install that release's updater by hand, as **"could not update
     itself"** above says, but only its steps 1 to 3 and the `sudo rm` of
     its step 4.
  3. Do step 6 of the same steps as in 1, **"Let the updater start by
     itself again"**.

  If the log also says "PARISHKIT_UPDATE_RUN_ID is set, but", neither is too
  old, and this does not help: report it as a defect.
- **"names no updater to update itself to", "does not accept this one's
  hand-off number" or "names another updater of this release":** the
  newer release's record is not one the updater can update itself from.
  Nothing was copied or changed, and the site runs as it did; this is a
  defect of that release, told once. Wait for a fixed release, which
  the next run installs. For the hand-off number alone, the release's
  updater can also be installed by hand, as **"could not update itself"**
  above says, since `--install-self` asks no hand-off.
- **"records a hand-off from updater … that a run cut short left":** an
  update was cut short as it handed over to a new updater. Nothing was
  stopped. The next run that may install an update clears the `handoff`
  record by itself, says so in the update log ("The hand-off for … was cut
  short") and goes on: nothing to do. With automatic updates off or held,
  or an update policy file that cannot be used, the timer's runs leave it,
  and `sudo parishkit-stewardship-update --now` clears it. Only a run that
  ends refused with these words, or with "records an unfinished hand-off,
  but cannot be read", may need a person, and its message says what to do.
  "The copy" below is the updater the message names after "to" (with a
  record that cannot be read, the newest release's), installed by hand as
  **"could not update itself"** above says. By what the message says of
  the installed updater:
  - "cannot be verified now": wait, since the next run tries again by
    itself. If it lasts although the server reaches GitHub, install the
    copy.
  - "whose verified release record does not name it": it is not its
    release's updater, and its own `--install-self` would refuse too.
    Install the copy.
  - "The installed updater … cannot be read": it is missing, damaged, or
    others than root may change it, so do not run it. Copy the new one
    out; if a file is there, move it aside
    (`sudo mv /usr/local/sbin/parishkit-stewardship-update /root/parishkit-stewardship-update.aside`);
    then install the copy.
  - "this run was started from another", or the record itself is the one
    that "cannot be read": run the installed updater's own
    `sudo /usr/local/sbin/parishkit-stewardship-update --install-self`. It
    checks itself against its own release's verified record, installs its
    units and removes the record. If it refuses or cannot start, install
    the copy.

  Then run `sudo parishkit-stewardship-update --now`, which updates itself
  again if it must.
- **"is no longer the file this run was started from, so this run changed
  nothing":** another run installed a new updater while this one was
  starting or waiting. Run the same command again (the timer's run tries
  again by itself). If no file is at the path the message names, install
  the newest release's updater by hand, as **"could not update itself"**
  above says.
- **"handoff failed (…). This run stopped nothing, and the next one tries
  again":** the updater could not clear that record, or take over from the
  one before it. If every run says so, look at the reason in the brackets:
  most likely the disk is full or failing (`df -h /var/lib /usr/local`,
  `sudo dmesg | tail`).
- **`--install-self` refuses:** nothing was changed.
  - "is not the one … verified release record names": the copy is not
    that release's updater; take it out of the verified image again.
  - "The installed updater, X, is newer than this one": install a copy
    of X's updater, or a newer one's, never an older.
  - "its release cannot be read from it", or "The installed updater …
    cannot be read": nothing tells the installed updater's release. Move
    it aside by hand
    (`sudo mv /usr/local/sbin/parishkit-stewardship-update /root/parishkit-stewardship-update.aside`),
    then repeat step 3.
  - "state.json is missing": record the running release first, as
    **"missing, damaged or not root's alone"** above says.
  - "is not marked failed": as **"is not marked failed"** above says.
- **"The updater's units could not be written", "telling systemd to read
  the units again failed" or "asking systemd how … stops failed":** every
  run that installs a release first puts the updater's systemd units in,
  and that failed, before anything was changed; it is told once. The
  next run that installs tries again. If it keeps failing, see that
  systemd answers (`sudo systemctl daemon-reload`) and that
  `/etc/systemd/system` can be written.
- **Deferred, "units were in already, so something else gives it
  less":** the updater's service runs with less time to stop than its
  own unit gives, though its unit file is in place, so it puts off every
  update. Look for a drop-in that shortens it
  (`systemctl cat parishkit-stewardship-update.service`), remove it, and
  run `sudo systemctl daemon-reload`.
- **The [scripted upgrade](#scripted-upgrade) refuses,** since the updater
  upgrades the server: `sudo parishkit-stewardship-update --now`. Only if the
  updater cannot (it says a release "needs a newer updater", or is refused
  at `prune` as **"prune: removing old release images failed"** above says),
  set `STEWARDSHIP_BESIDE_UPDATER=1` for that one command, and follow steps
  1, 2, 5 and 6 for the upgrade too.

The image clean-up (`tools/stewardship-prune-images.sh`) and the
[development deploy](#pre-launch-fast-deploys) take the same locks and refuse
for the same reasons, with nothing removed, built or stopped.

- **The clean-up** must run as root there. (An update runs it too, under
  the locks it already holds.) If it refuses, leave it until the
  update has ended or is settled; never set the updater's files aside for it.
  Its `--dry-run` takes no lock.
- **If one was killed outright,** the call it was waiting for goes on and
  keeps the locks, as with the tools above. A deploy's call has no time
  limit, so one that hangs keeps them until you end it:
  1. `sudo fuser -v` and the lock shows the deploy as `bash`, with its
     process ID; with a `timeout` (`gnutimeout` on Ubuntu 26.04) beside it,
     it is another tool, so let that finish. `ps -o pid,etime,args --ppid ID`
     shows the `docker` command it waits for, and since when. Try each `bash`
     if there are several.
  2. A `run` has a container of its own, perhaps at work on the database, and
     ends with it: see
     [its section](#a-one-off-container-that-does-not-end).
  3. Any other, such as a `build`, `pull`, `push` or `up`, is safe to end,
     since the next deploy does it again: `sudo kill` with the ID of that
     `docker` command. The locks then go. Never end the `bash`: the locks
     would go, and the command go on.
- **After a development deploy of a checkout,** what runs is no release, so
  the updater refuses every update. What it should record then, and whether
  the deploy should refuse a server with the updater, is not decided yet.
  After one of a released image, go on with step 5 above.

#### The update policy

The policy says when the updater, started by its timer, may look for a new
release and install it. An Administrator sets it in the portal: **System >
Updates**. `--now` and `--resume` do not wait for what it says.

The portal keeps it in one small file,
`/etc/parishkit-stewardship/policy/update-policy.json`. Write that file by hand
only if the Updates page has no **Save**, if its line about the settings names
this section or comes back after a save, or if the portal cannot be opened. The
portal shows what was written by hand, and its next save replaces it.

**If there was never a file,** the updater uses this default: every day
between 02:00 and 05:00, in the server's own time zone, it installs the
newest release that is at least two days old, with no campaign hold. So a
timer that is on installs updates even if nobody wrote a policy.
`timedatectl show --property=Timezone --value` names the server's time zone.
It is often UTC, by which 02:00 is the evening before in most of the United
States.

**To write or change the policy by hand:**

1. Look at the directory that the file belongs in, and the one above it:
   `sudo stat -c '%u:%g %a' /etc/parishkit-stewardship /etc/parishkit-stewardship/policy`
   must say `0:0 700`, then `10001:10001 755`. An upgrade, and a run of the
   installer, make them so. User 10001 is the account that the site runs as,
   which has no name on the server; only root may enter the upper one. If it
   says anything else, or that there is no such directory, run these two
   commands. They change nothing that is in the directories:

   ```sh
   sudo install -d -o root -g root -m 00700 /etc/parishkit-stewardship
   sudo install -d -o 10001 -g 10001 -m 00755 /etc/parishkit-stewardship/policy
   ```

   But if `stat` says `777`, or an upgrade said that one of the two is a link
   or a file, do not run them: look with
   `sudo ls -ld /etc/parishkit-stewardship /etc/parishkit-stewardship/policy`.
   A line that starts with `l` or `-` is a link or a file: move it to another
   place, then run the two commands. If both lines start with `d`, run them.
2. Write the new file beside that directory, not in it. The site itself may
   write in the directory, so never open or change a file there with `sudo`:
   `sudo nano /etc/parishkit-stewardship/update-policy.json`. If it opens an
   old one, delete all its lines. Write this, with your own choices.
   As it stands it is the default, with the time zone named. To save, press
   Ctrl-O and Enter; to leave, Ctrl-X.

   ```json
   {
     "format": 1,
     "check": true,
     "install": true,
     "cadence": "daily",
     "window": {
       "start": "02:00",
       "end": "05:00",
       "time_zone": "America/New_York"
     },
     "deferral_days": 2,
     "campaign_hold": false
   }
   ```

3. Look for typing mistakes:
   `sudo python3 -m json.tool /etc/parishkit-stewardship/update-policy.json`
   must print the file again. If it prints an error instead, look at the line
   it names and the one before: most likely a comma or a quotation mark is
   missing, or there is a comma after the last line of a group.
4. Put it in place, which replaces the one there:

   ```sh
   sudo chmod 644 /etc/parishkit-stewardship/update-policy.json
   sudo mv -T /etc/parishkit-stewardship/update-policy.json /etc/parishkit-stewardship/policy/update-policy.json
   ```

   Then `sudo stat -c '%u %a' /etc/parishkit-stewardship/policy/update-policy.json`
   must say `0 644`: root's own file, which the site may read. (The updater
   takes a file of user 10001's as well.) If `mv` says that it cannot
   overwrite a directory, something in the site made one there, which the site
   itself never does: remove it with
   `sudo rm -r /etc/parishkit-stewardship/policy/update-policy.json`, run the
   `mv` again, and tell IT.
5. See what the updater makes of it:
   `sudo parishkit-stewardship-update --check-host`. It changes nothing. After
   its checks of the server it shows the update policy: where it comes from,
   what is wrong with the file, if anything, and when updates install. It must
   come from this file, with your choices. If it comes from the last good copy
   or is the default, or there is a warning about the file, put right what it
   names, and run this again. But if it says that the directory belongs to
   user 10001, not root, leave the directory as it is: this updater is of
   stewardship-v1.58.0 or before, which did not know that owner yet. Run
   `sudo parishkit-stewardship-update --now`, which replaces the updater
   first, then this check again.

The updater reads the file each time it runs, so nothing needs a restart.

Every line of the example is needed. What each one means:

- **`format`** is always 1.
- **`check`** and **`install`** are `true` or `false`. With `install` false,
  the updater still looks once a day, names in the update log the release it
  found, and installs nothing. Home names that release too, once it is old
  enough. With `check` false it does not even look: Home says that checks are
  turned off, no alert comes for missing checks, and nobody learns of a new or
  a withdrawn release. To stop only the installing, set `install` to false
  instead.
- **`cadence`** is `hourly` (each hour of the window), `daily` or `weekly`.
  With `weekly`, add a line for the day below that one, in English and in
  small letters: `"weekday": "sunday",`. The updater then looks only on that
  day, and Home and the alert wait ten days before they say that no check
  has worked. With `install` false or `campaign_hold` true it looks once a
  day whatever the cadence, and they wait three days.
- **`window`** is when an update may start, from 00:00 to 23:59, for at least
  an hour. One that has started may finish later. An end at or before the
  start is on the next day.
- **`deferral_days`,** from 0 to 30, is how many days old a release must be.
- **`campaign_hold`:** with `true`, the updater installs no release at all,
  security fixes included, whether or not a campaign is live. Nothing turns
  it off when the campaign ends: somebody must set it back to `false`. A
  person can still update with `--now`.

**If the file is damaged or gone,** the updater goes by the last good one, of
which it keeps a copy (`/var/lib/parishkit-stewardship/update-policy.json`;
do not change that one). So deleting the file does not bring the default
back: write the default's values instead. If there is no good copy to go by,
because the copy is damaged, or the file is damaged and was never good, it
installs nothing until you write the file again. An Administrator can do that
in the portal: saving good settings on the Updates page replaces a damaged or
missing file. Only where that page has no Save, or the warning comes back, do it
here.

The exact rules are in the host-tooling spec's
[Timer and policy](../specs/host-tooling/spec.md#timer-and-policy) (P-9).

### Changing a setting without an update

For three settings of an installed site: `admin_starts` (under
`authentication_limits`), `bulk_send_batch` and
`export_download_window_minutes`. An update applies an edited `admin_starts`
too, but only an update to another release. The site is closed for some
minutes. Don't do this while Family email is being sent, or while System health
says that Mail is **Halted**: starting again lifts the halt unseen. *Not tried
by hand.*

Work in a root shell (`sudo -i`): `docker compose ls --all` shows the project
and its Compose file, and `docker compose ...` below means
`docker compose -f COMPOSE_FILE -p PROJECT`.

1. On a server [with the updater](#on-a-server-with-the-updater), do that
   section's step 1: these steps take no lock.
2. Write down what runs now: the services, the image's complete digest
   (`IMAGE`), and the three settings (`null` means the default: 20 for the
   batch, 60 for the window). `RUNTIME_ROOT` is `/opt/parishkit`, unless yours
   differs:

   ```sh
   docker compose ... ps
   docker inspect --format '{{.Config.Image}}' $(docker compose ... ps --quiet web)
   jq '.deployment | {admin_starts: .authentication_limits.admin_starts, bulk_send_batch, export_download_window_minutes}' RUNTIME_ROOT/config/services/worker.yaml
   ```

3. Write the new value in the deployment YAML, and change nothing else there.
   All are whole numbers:

   | Setting | Where in the YAML | From | To |
   | --- | --- | --- | --- |
   | `admin_starts` | in `authentication_limits:`, under `deployment:` | 1 | 1000 |
   | `bulk_send_batch` | directly under `deployment:` | 1 | 100 |
   | `export_download_window_minutes` | directly under `deployment:` | 15 | 240 |

   Nothing here looks for another changed field while the site is up, and step
   5 refuses one with the site down. So compare the rest of the YAML with the
   installation's record now, as
   [Changing the YAML](../development/stewardship-deployment.md#changing-the-yaml-of-an-installed-site)
   shows in its step 1.

4. Stop every service that runs except `postgres`, `valkey` and `caddy`:
   `docker compose ... stop SERVICES`.
5. Render the settings again, with the image that ran. Put numbers in place of
   both `BATCH` and `MINUTES`: the new one, or the one that step 2 showed (20
   and 60 for `null`). They win over the YAML.

   ```text
   docker run --rm --init --network none --user 10001:10001 --read-only \
     --cap-drop ALL --security-opt no-new-privileges:true \
     --tmpfs /tmp:rw,nosuid,nodev,noexec,mode=1777 \
     --mount type=bind,source=RUNTIME_ROOT,target=RUNTIME_ROOT \
     --mount type=bind,source=/path/to/deployment.yaml,target=/run/operator.yaml,readonly \
     -e PARISHKIT_STEWARDSHIP_BULK_SEND_BATCH=BATCH \
     -e PARISHKIT_STEWARDSHIP_EXPORT_DOWNLOAD_WINDOW_MINUTES=MINUTES \
     IMAGE retarget-image --config /run/operator.yaml --image IMAGE
   ```

   It must print `documents_changed` with a number above 0. With 0, the files
   had these values already: unless an earlier try wrote them, look at your
   numbers and the YAML.

   "image retarget refused" has the same words for every cause. Look for a
   service or a backup that still runs (`docker ps`; let a backup end), a number
   outside its range or not filled in, and any other change in the YAML
   ([put the old value back](../development/stewardship-deployment.md#changing-the-yaml-of-an-installed-site)).
   For none of these was anything written. Correct it and repeat. To give up, put
   the YAML back and go on.
6. Start the services you stopped, and no other. First
   `docker compose ... start web`; once `docker compose ... ps web` says
   `healthy`, `docker compose ... start` with the other names. A stopped
   container reads the new files when it starts.
7. See that a running service has the new values. This reads the file inside
   its container:

   ```sh
   docker compose ... exec -T worker cat RUNTIME_ROOT/config/services/worker.yaml | jq '.deployment | {admin_starts: .authentication_limits.admin_starts, bulk_send_batch, export_download_window_minutes}'
   ```

8. On a server with the updater, do its section's step 6.

### Scripted rollback

On a server with the updater, start with
[its steps](#on-a-server-with-the-updater).

`tools/stewardship-upgrade.sh --rollback` performs the application-only
rollback above, with the same settings, safety structure, logging and checks
as the [scripted upgrade](#scripted-upgrade); `STEWARDSHIP_IMAGE` names the
previous release's digest, as the operators' notes record it. It runs on a
computer with a checkout; without one, go back
[on the server itself](#without-a-checkout).

```sh
STEWARDSHIP_HOST=HOST STEWARDSHIP_UUID=UUID STEWARDSHIP_PROJECT=PROJECT \
STEWARDSHIP_IMAGE=IMAGE@sha256:PREVIOUS_DIGEST tools/stewardship-upgrade.sh --rollback
```

It never restores a database, and it decides which case it is in the way
this section does: it renders the *previous* image's upgrade check and
runs it as the advisory preflight before anything stops, and again,
decisively, once `web` has stopped and before anything is retargeted.
Only `t` (the schema and every right already match the previous image) lets
it continue; on anything else it refuses and names this
section's database-restore rollback. (If the release added rights and no
migration, first look at [which ones](#when-a-release-added-only-rights): some
can be taken back without a restore, and the check of v1.61.0 or older does
not see an added right to run a function.)
The first refusal, before anything
stops, changes nothing; only the second, after `web` stopped, starts every
online service again, since nothing was retargeted.
`STEWARDSHIP_SCHEMA_CHANGE` is refused rather than ignored. It then runs
`retarget-image` with the previous digest in the previous image, passing no
bulk send setting at all (not even the batch), so the previous release
renders its own bulk settings from the deployment YAML: a rollback to a
release that still had the bulk switch (1.33.0 or earlier) renders it off
unless the deployment YAML sets `bulk_family_send: true`, as the script
prints, and with it off that release sends one at a time. It skips step 4, collects the previous
release's static files again in the previous image and refreshes them in place
(never from the copy kept at `cache/static.PREVIOUS_DIGEST`, which can be
another release's after an upgrade that failed and was repeated,
[#4086](https://github.com/epiphany40223/parishkit/issues/4086)), keeps the replaced tree
under the replaced digest's name, and starts and checks as step 6 does,
reading the service list from the re-rendered file so a service only the
newer release had is neither started nor reported. The required backup
before `web` stops runs in the current image, whose schema it matches. If
the previous image's `retarget-image` refuses, the cause is the deployment
field case above; the script leaves the maintenance page up and says so.
The previous release's image is normally still on the host, since the
[scripted upgrade](#scripted-upgrade)'s image pruning keeps the replaced
release and the newest few others; if it was removed, the rollback's pull
fetches it again.
A rollback to a release that pins another PostgreSQL or Valkey image moves
the running service back to it. When the upgrade failed because the new
PostgreSQL did not start, the rollback first needs commands run by hand, and no
database restore ([Service images](#service-images-3126)).
A rollback from the release that added PostgreSQL's source rules also
stops everything but `caddy` once and must run from that release's
checkout (see [Database connection sources](#database-connection-sources-2111)).
The rollback was first rehearsed on a test server on December 24 and 25,
2026. The updater runs the same one when it goes back by itself
([its rules](../specs/host-tooling/spec.md#stewardship)), but that one keeps
the export download window and the bulk send batch. A rollback by hand keeps
neither: each comes from the deployment YAML or is the default (60 minutes,
20 messages), and later upgrades do not bring the old value back. The
updater's also goes on when its backup's off-site copy fails. A rollback by hand
does not: if the site is down and the internet is bad, use
[the next section](#a-site-that-is-down-while-the-internet-is-bad).

#### Which release to go back to

Run this on the server, in a root shell (`sudo -i`), with your own runtime
root:

```sh
jq -r .services.web.image /opt/parishkit/config/services/compose.json
grep -sHE '==>.*(Upgrading|Rolling|services healthy)' \
  /var/log/stewardship-upgrade-*.log /var/log/stewardship-rollback-*.log |
  sort -s -t - -k 3,3.16
jq -r .from_image /var/lib/parishkit-stewardship/changing
```

The first prints the release you leave, `IMAGE@sha256:NEW_DIGEST`. The second
shows every run, the oldest first: how it began (`Upgrading … from … to …`)
and, only if it ended well, `… all N online services healthy`.

1. See where the last `Upgrading` line goes to. If that is not `NEW_DIGEST`,
   that upgrade never changed the release, or was undone since. Do not go back
   because of it: do what the last lines of its log say. (If a rollback
   failed, repeat it with the digests it had.)
2. Find the last `Upgrading` line that goes to `NEW_DIGEST` from another
   digest. That other one is `PREVIOUS_DIGEST`, but only if an earlier line
   says that it ended `healthy`. If none does, it may have failed too: find in
   the same way, further up, which release it came from, and ask the same of
   that one.
3. The third command answers only on a server with the updater, after an update
   that failed. It must name the same release. If the logs gave no answer,
   since they do not show how the site was installed, take this one, unless it
   is `NEW_DIGEST`. (`No such file` is no error.)
4. If there is still no answer, or there are two, do not guess. Go back only to
   a release that the operators' notes name as the one that ran before.
   Without that, only a restore helps, or the person who looks after ParishKit.

#### Without a checkout

The rollback itself runs on the server, by a script that the image of the
release you leave holds. So it can also be started there, with the same checks:
it refuses, for one, if that release changed the schema or a right, and then
only a restore goes back, unless it added only rights. (Going back to v1.61.0
or older, it does not see an added right to run a function.) If that release may have added
rights and no migration, first do [the steps for that](#when-a-release-added-only-rights).
Only the removal of old images is left out. *Not tried by hand.*

Work in a root shell inside `tmux` (`sudo -i`, then `tmux`), so that a lost
connection stops nothing: `sudo -i` and `tmux attach` bring it back. If there
is no `tmux`, `apt-get install tmux` gets it.
[Commands and generated paths](#commands-and-generated-paths) says how to find
`PROJECT` and your runtime root.

1. On a server with the updater, first do step 1 ("Keep the updater from
   starting by itself") of [its section](#on-a-server-with-the-updater).
2. Find `NEW_DIGEST` and `PREVIOUS_DIGEST` as
   [Which release to go back to](#which-release-to-go-back-to) says, and the
   deployment's `UUID`:

   ```sh
   jq -r .deployment /opt/parishkit/config/deployment/bootstrap.json
   ```

3. Take the script out of the image of the release you leave:

   ```sh
   docker run --rm --pull never --network none --entrypoint cat \
     IMAGE@sha256:NEW_DIGEST \
     /usr/local/share/parishkit-stewardship/host/stewardship-upgrade-host.sh > upgrade-host.sh
   ```

   It must print nothing. If it prints anything, do not go on: `upgrade-host.sh`
   is empty, and step 4 would do nothing without a word. `No such file` means
   that the release is too old for this: use a checkout. If it finds no such
   image, look at `NEW_DIGEST` again.
4. Go back, with your own runtime root and deployment YAML if they differ:

   ```sh
   bash upgrade-host.sh IMAGE IMAGE@sha256:PREVIOUS_DIGEST \
     /opt/parishkit PROJECT /etc/parishkit/stewardship-deployment.yaml \
     UUID 0 rollback
   ```

   It is good when it says `all N online services healthy`. Otherwise do what
   its last lines say. On a server with the updater they also name
   `--record-running`: step 5 comes to it.
5. On a server with the updater, go on with step 4 ("After a rollback") of
   [its section](#on-a-server-with-the-updater).

### A site that is down while the internet is bad

Use this only when a failed upgrade left the site down and the server's own
internet connection is bad and will not be back soon
([#4023](https://github.com/epiphany40223/parishkit/issues/4023)). If the site
is up, or the connection will soon be back, wait instead.

Both ways to bring the site back normally need the internet: to fetch the
release, and to copy the new backup off-site. With
`STEWARDSHIP_WITHOUT_INTERNET=1` the scripts use only what is on the server.
They still make a new backup first, and check every file of it, but its
off-site copy comes later.

1. Use a computer that reaches the server without the internet, such as one
   on the same network. Its checkout must be of the release that failed, or
   newer, and have this section: an older one ignores the setting without a
   word. With no such computer, see
   [On the server itself](#on-the-server-itself).
2. Find the release to go back to, `PREVIOUS_DIGEST`, as
   [Which release to go back to](#which-release-to-go-back-to) says. The one
   that failed (`DIGEST`, and `FAILED_DIGEST` below) is where the last
   `Upgrading` line there goes to.
3. On a server with the updater, first read the last lines of
   `/var/log/parishkit/stewardship-update.log`.
   - If they give "The shortest way back", do its steps 1 to 3 (under
     **Failed** in [On a server with the updater](#on-a-server-with-the-updater))
     instead of the rest here: they need no internet.
   - Otherwise do step 1 of the numbered steps there. If the script then says
     "is not marked failed", run
     `sudo parishkit-stewardship-update --record-running` once. Without the
     internet it ends refused, but first it starts again what the update had
     stopped, or marks the change failed. If the site is still down, run the
     script again.
4. Run one of these, with your usual settings
   ([what `PROJECT` is](#commands-and-generated-paths)):
   - **Go back** to the release before, if the failed one changed neither the
     schema nor a right (the script checks, and refuses otherwise, but going
     back to v1.61.0 or older it
     [does not see every right](#when-a-release-added-only-rights)):

     ```sh
     STEWARDSHIP_WITHOUT_INTERNET=1 \
     STEWARDSHIP_HOST=HOST STEWARDSHIP_UUID=UUID STEWARDSHIP_PROJECT=PROJECT \
     STEWARDSHIP_IMAGE=IMAGE@sha256:PREVIOUS_DIGEST tools/stewardship-upgrade.sh --rollback
     ```

   - **Go on** to the release that failed, once the cause is gone. Leave out
     `STEWARDSHIP_BESIDE_UPDATER=1` on a server without the updater. On one
     with it, this takes the place of `--resume`, which needs the internet:

     ```sh
     STEWARDSHIP_WITHOUT_INTERNET=1 STEWARDSHIP_BESIDE_UPDATER=1 \
     STEWARDSHIP_SCHEMA_CHANGE=1 \
     STEWARDSHIP_HOST=HOST STEWARDSHIP_UUID=UUID STEWARDSHIP_PROJECT=PROJECT \
     STEWARDSHIP_IMAGE=IMAGE@sha256:DIGEST tools/stewardship-upgrade.sh
     ```

   The run is good when it says `all N online services healthy`. Until the
   internet works, nobody can sign in to Admin with Google, and no email is
   sent. Both come back by themselves.
5. The last lines warn that the backup is only on the server. Once the
   internet works, the [uploader's cron line](stewardship-backup-runbook.md#the-uploaders-cron-line)
   copies it within minutes, as long as it is one of the three newest sets and
   no newer one was copied first. Check on System health that this set, or a
   newer one, was copied. Until then System health and its alert report the
   missing copy as always.
6. On a server with the updater, go on with steps 5 and 6 of its steps once
   the internet works: `--record-running` needs it to record the release, and
   the updater installs nothing before.

If it refuses:

- **"rollback is not possible":** neither the release nor the database was
  changed. Go on to the failed release instead. If that fails too, and that
  release added rights and no migration,
  [take them back](#when-a-release-added-only-rights), with the
  command above for its rollback. Otherwise only a database restore is left,
  and it needs the internet: leave the maintenance page up until the
  connection is back, or until the server has another one, such as a phone's.
- **"Web runs":** the site is not down, so nothing was changed. If visitors
  see only errors although `web` runs, because it started but never became
  healthy, stop it, then run the command again. Never stop a `web` that
  serves. (`sudo docker compose ls --all` shows the project and its file.)

  ```sh
  sudo docker compose -f COMPOSE_FILE -p PROJECT stop web
  ```

- **"is not on this host":** that release's image, or a PostgreSQL, Valkey or
  Caddy image it needs, was removed or never fetched. That way needs the
  internet; try the other one.
- **"TIMEOUT: waiting for the off-site copy lock":** an earlier upload hangs on
  the bad connection. Nothing was changed. Stop it with the two commands that
  the message gives (with `sudo`), and run the script again at once: cron
  starts the next upload within five minutes, and once the script holds the
  lock none can start. Leave the uploader's cron line in place, whatever other
  sections say: the run needs it. If no upload runs, an earlier upgrade or
  rollback may still go on:
  [If an upgrade was interrupted](#if-an-upgrade-was-interrupted).
- **"The backup is not whole on this server":** the disk may be failing. Look
  at it before anything else. The site stays down, on the release it had.

#### On the server itself

When only the bad connection leads to the server from outside, work on its own
screen, or its provider's console, in `tmux`. The failed release's image has
the script, if that release is new enough to have this section; an older one
ignores the setting and tries to fetch the image. Take it out:

```sh
sudo docker run --rm --pull never --network none --entrypoint cat \
  IMAGE@sha256:FAILED_DIGEST \
  /usr/local/share/parishkit-stewardship/host/stewardship-upgrade-host.sh > upgrade-host.sh
```

Then, in place of the command in step 4, run this to go back. The runtime root
and the deployment YAML are the defaults here; use yours, and your own
[`PROJECT`](#commands-and-generated-paths):

```sh
sudo env STEWARDSHIP_WITHOUT_INTERNET=1 bash upgrade-host.sh \
  IMAGE IMAGE@sha256:PREVIOUS_DIGEST /opt/parishkit PROJECT \
  /etc/parishkit/stewardship-deployment.yaml UUID 0 rollback
```

To go on instead, name the failed release's digest, end with `1 upgrade` in
place of `0 rollback`, and on a server with the updater put
`STEWARDSHIP_BESIDE_UPDATER=1` before `bash` too.

## Known v1 limitations

- A worker or mail-dispatch container that exits with status 70 stopped
  itself on purpose (see the runtime guide's worker section): Compose
  restarts it and the interrupted task recovers through its lease. If the
  sibling process (source, or second mail) stopped itself, the container
  exits 1 instead, with the same CRITICAL line in its log. No
  incident opens for it; if it repeats, read the `task_failed` CRITICAL
  line and the timeout entry before it, and report the task.

- An upgrade cannot add a SQL login, a once-generated password, a runtime
  path or a baseline table to an existing deployment. Before the schema
  freeze such a release is taken by reinstalling; after the freeze, new
  tables arrive as forward migrations, and a release needing a new login or
  path needs a provisioning-extension step that does not exist yet and must
  be built with that release.
- The upgrade admission is the reduced form of OPS-04.03: a recorded backup
  within 24 hours stands in for verified restore evidence, which the backup
  runbook's restore drill supplies by hand. Automated readiness checks and
  upgrade-path tests are deferred; the operator follows this runbook by hand
  and the backup is the safety net.
- An upgrade cannot narrow a runtime grant on a table that still exists: the
  grant command refuses a login that already holds a privilege the release
  no longer lists, and nothing revokes it. Before the schema freeze such a
  release is taken by reinstalling; after it, the release must bring its own
  revocation step.
- The image is single-architecture (`linux/amd64`); the host must be x86-64.
- Restore is a manual procedure and may require re-sending some Family links
  by hand, as the launch scope records for the pre-launch gate to approve.
- Keys generated at install are not rotated during v1.

The [runbook corrections ledger](stewardship-runbook-corrections-reviews.md)
records how the upgrade, rollback and restore procedures were last checked
against the code.
