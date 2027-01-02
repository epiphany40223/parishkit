# ParishKit Sync — Core

The Django application that hosts sign-in, administration, settings and the
scheduler. Overview and goals: [Sync spec](../spec.md). General UI rules:
[ParishKit UI conventions](../../ui-conventions/spec.md). Sync's UI:
[Sync UI spec](../ui/spec.md).

## Process model

- One container runs gunicorn with **one worker**; the worker also hosts the
  scheduler thread (see [jobs](../jobs/spec.md)). gunicorn listens only on a
  private Podman network behind the Caddy proxy (see
  [HTTPS](../deployment/spec.md#https)); Django trusts the proxy's forwarded
  scheme and host headers from that network only.
- SQLite in WAL mode on a data volume holds config, credentials, users,
  logs, audit records and module state.
- The admin UI requires JavaScript and refreshes live regions in place rather
  than holding long-lived connections.
- **Maintenance barrier:** while an update holds it (see
  [Updater](../deployment/spec.md#updater)), every page says that Sync is being
  updated or repaired, and changes are refused with the same words. The updater may
  write a short reason into the barrier's flag file; its first line is shown
  with the message.
  - Exempt, because none of them changes configuration: signing in,
    signing out, and saving an administrator's appearance (a display
    preference). A view is exempt only when it is marked
    `maintenance_exempt`; every other change waits for the update.

## Sign-in

- OpenID Connect through django-allauth, with presets for **Google** and
  **Microsoft Entra**. Each parish registers its own OAuth client; the setup
  wizard explains how.
- There are no local passwords.
- The sign-in page, its outcomes (refused, a different account, signed out,
  session ended, did not finish, signing in) and their wording are the
  [Sync UI spec's Sign-in](../ui/spec.md#sign-in). Each outcome re-renders
  the one page with one notice and a page title that names it. A verified
  account that isn't on the list sees the address it used, on that page alone:
  it is never in a log or an audit record, and no browser keeps the page. No
  other refusal shows anything about the account. Only this page's
  Content-Security-Policy lets a form submit beyond Sync itself, to the
  configured provider's authorization origin alone, because the sign-in
  button's POST redirects there ([UI-S-001](../../ui-conventions/spec.md#security-relevant-ui)).
- Sign-in returns to the page the administrator was going to, if it is a
  page on this site (never another site). Every sign-in asks the provider
  to show its account chooser, so after a refusal "Sign in with a different
  account" lets another account be picked.
- Only addresses on the **administrator allowlist** may sign in. Each entry
  is one specific address (with Entra, a user principal name, which the
  [pages ask for](../ui/spec.md#the-administrators-address)); there are no
  domain-wide or group-membership rules.
- **Verified identity:**
  - Google: the ID token's `email_verified` must be true.
  - Microsoft Entra: the app registration is **single-tenant**, pinned to the
    parish's own tenant ID, and only tokens from that tenant are accepted;
    the address matched is the tenant's `preferred_username` (UPN), not the
    unverified `email` claim. This closes the multi-tenant "nOAuth"
    account-takeover hole.
- **Subject binding:** at first sign-in the (issuer, subject) pair is
  recorded on the allowlist entry. After that it is authoritative: the same
  address arriving with a different subject (a re-created account, or an
  address reassigned to someone else) is refused and audited. An
  administrator resets the binding with Unlink account on the
  [Settings](#settings) page; the next account that signs in with the
  address is bound.
- Sessions, cookies and CSRF tokens use Sync-specific names so they cannot
  collide with another ParishKit portal on the same host.
- **Session lifetime:** the same as Stewardship's Admin portal, 60 minutes
  idle and 12 hours absolute. A page's automatic refresh does not count as
  activity, so an open tab still times out; once the session has ended,
  the refresh gets a "signed out" answer it can act on, never the sign-in
  page ([UI-S-003](../../ui-conventions/spec.md#security-relevant-ui)). The
  next page the person opens is the sign-in page with the "session ended"
  notice.

## First-run setup

1. `sudo parishkit-sync setup`, run on the server, generates a **one-time
   setup code** (a token) and prints it with the setup address. The
   installer names that command at its end, and never shows a code itself
   (see [deployment](../deployment/spec.md#installer)). The code is typed
   into the setup page, never put in the address.
2. The setup wizard, reached only with that code, walks the administrator
   through: choosing the identity provider and entering its OAuth client;
   naming the first administrator; escrowing the credential master key (see
   [credentials](../credential-store/spec.md#master-key)); and the timezone and
   core settings.
3. Finishing setup invalidates the code. Later changes happen in Settings.

Until setup has finished, every page except the wizard and the health check
says that setup isn't finished and links to the wizard. The wizard shows
each step as done, current or still to do; a step opens once every step
before it is done.

### Host-side recovery

If nobody can sign in (the only administrator's account was re-created, the
OAuth client broke, or the allowlist is wrong), recovery happens on the
host, which is already trusted with the master key. A management command
run inside the container (for example `parishkit-sync recover`) can reset
an allowlist entry's subject binding, add an allowlist entry, or issue a new
one-time setup code that reopens the identity-provider step. Every use is
audited and notified.

The wizard follows [UI-R-040](../../ui-conventions/spec.md#wizards): a step
bar, Back, and a primary that reads "Continue to …" (the next step's name),
or "Save and continue" once the step has changes. Its steps and help are
the [Sync UI spec's wizard](../ui/spec.md#first-run-setup-wizard).

Setup saves are configuration, so the maintenance barrier refuses them like
any other change; they are not among its exemptions.

## Settings

Core settings are configured once and shared by every module:

- Identity provider and the administrator allowlist.
- Parish timezone.
- ParishSoft connection: the key (a credential slot) and the one organization
  that is the parish's ([below](#the-parishsoft-connection)).
- Notification channel(s) and the level that triggers a notification.
- Mail: the account that sends, which is the credential in the core's slot
  `mail`, and the sender's name (see [providers](../providers/spec.md#mail)).
- Updates: on/off, deferral window, maintenance window (see
  [deployment](../deployment/spec.md#updater)).
- Logging retention (see [logging](../logging/spec.md#retention); the
  page's Logs section is in the
  [UI spec](../ui/spec.md#settings)).
- Jobs: how long an update waits for running jobs (see
  [During an update](../jobs/spec.md#during-an-update)), and the maximum
  concurrent module runs (see [jobs](../jobs/spec.md#concurrency)).

These replace the blocks every legacy YAML file repeated (`common`,
`logging`, `slack`, `parishsoft`, `google`, `email`).

**Settings**, under Administration in the menu, has a section for each,
each on its own page with its own address and reached from a row of
section links. Its UI follows the [Sync UI spec](../ui/spec.md#settings)
(the sections and their order, the in-place helper, the configuration
form and the collection table):

- **Saving.** Each section saves in place
  ([UI-R-010](../../ui-conventions/spec.md#controls-and-saving)), and
  its Save is unavailable with "No changes to save" until something
  changes. The setup wizard and the page share one set of change
  functions, so they validate and audit alike; each change is audited
  with the administrator as the actor.
- **Out of date.** Each form carries its section's version. A save based
  on an older version is refused, never merged
  ([UI-R-004](../../ui-conventions/spec.md#pages-and-navigation)). The
  provider and the time zone keep the edits until a reload; the
  administrators section shows the current list, keeping a typed address.
  A first sign-in binding an account does not change the list's version.
- **Sign-in provider.** As in the wizard: the secret is shown only as set
  or not set, with a field that replaces it. A new provider, client ID or
  tenant signs every administrator out (bindings reset), and the page says
  so before saving; a new secret alone does not. A saved secret belongs to
  one app, so a new provider, client ID or tenant needs a new secret too,
  and the secret's help asks for one.
- **Administrators.** A table with Remove and Unlink account, each asking
  first in a dialog. The last administrator cannot be removed: its Remove
  stays in place, unavailable, with the reason. Removing or unlinking your
  own address signs you out.
- **During an update** every save is refused (it is configuration, not an
  exemption), and the page's controls are unavailable with the reason
  until the update ends.
- **Logs.** How long logs and audit records are kept, and the size cap,
  each refused at its field outside the limits the
  [logging spec](../logging/spec.md#retention) sets.
- **Not yet built.** Settings that later issues own are listed, each with
  its issue, on the Coming later page until each arrives (the
  [Sync UI spec](../ui/spec.md#settings) lists them).

### The ParishSoft connection

Whatever reads ParishSoft first checks that the key opens the parish's own
organization. Which one that is, an administrator confirms in Settings; nobody
types its name (the Administrator, 2027-01-02).

- **The key** is stored and replaced on the Credentials page, as every key is.
  A new key stays, whatever a check says of it. Until ParishSoft has answered
  for it, the page says that it hasn't been checked yet.
- **Check connection** asks ParishSoft which organizations the key opens, once
  and for at most 30 seconds, without the time for finding ParishSoft's address
  (DNS), which the system itself bounds. It never changes which organization is
  confirmed. It is there for every administrator, one check at a time. If
  ParishSoft refuses the key or doesn't answer, or the check breaks, the page
  says so in Sync's words, and all stays as it was.
- **A new name** of the confirmed organization is taken over by a check, with an
  audit record, and the page says so: its number shows that it is the same.
- **Confirming** saves the organization's number and name, with the
  administrator in the audit record. If the key opens several organizations,
  none is chosen beforehand. Only what the check found can be confirmed, within
  10 minutes and while the same key is chosen.
- **A key that opens another organization** never changes the confirmed one by
  itself. The page warns, with the numbers of both, as two can have the same
  name.
- **Before the confirmed one is changed,** also by a choice among several, the page
  says how many ministries and workgroups that the modules' rules use belong to it,
  the rules that are off included: with another they would be missing, and each of
  those rules that is on would fail.
- **If the key opens only others,** the key is most likely what is wrong. So Choose
  another key stands first there, and is the strongest button.
- **The log** says how many organizations a key opens, not which: some may be
  other parishes.

## Pages

- **Dashboard:** module status, last and next run per job, current
  activity with live progress, alerts (broken references, failed runs, low
  disk, update status).
- **Modules:** enable, disable, schedule, configure, Run now, Preview (see
  [modules](../modules/spec.md)).
- **Runs:** history and live view (see [jobs](../jobs/spec.md#visibility)).
- **Logs** and **Audit** (see [logging](../logging/spec.md)).
- **Credentials** (see [credentials](../credential-store/spec.md)).
- **Settings** and **About** (current version, available versions, release
  notes; see [deployment](../deployment/spec.md#updater)).

## Shared code

The sign-in, allowlist and audit pieces may become a Django app shared with
Stewardship if they fit without changing Stewardship's behavior; that
extraction is its own change. Stewardship's allauth setup is prior art, but
Sync never imports `parishkit.stewardship`.

## Rejected approaches

- **Local passwords:** more to secure, and every parish already has Google or
  Microsoft accounts.
- **Multiple gunicorn workers:** each adds tens of MB; one worker is enough
  for a handful of administrators.
- **A sign-in rate limiter:** there is nothing to guess locally. Sign-in is
  OpenID Connect only, with no passwords, and the one-time setup token has
  at least 128 bits of entropy, is stored hashed and is compared in
  constant time. Revisit if a password or code ever becomes a way in.
