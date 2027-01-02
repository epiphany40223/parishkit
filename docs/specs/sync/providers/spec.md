# ParishKit Sync — Providers

Provider interfaces let Sync use different back-ends for the same job.
Overview: [Sync spec](../spec.md).

Each provider is an interface in shared code (`src/parishkit/`, outside
`sync/` and `stewardship/`) with one module per back-end, following the
existing `parishkit.email` `EmailProvider` pattern. Identity is the one
exception (see below). Back-ends are chosen in
core settings and use credential slots (see
[credentials](../credential-store/spec.md#slots-and-binding)).

| Interface | Back-ends now | Possible later |
|---|---|---|
| [Identity](#identity) | Google, Microsoft Entra | others via OIDC |
| [FileUpload](#fileupload) | Google Drive, including Shared Drives | OneDrive, SharePoint |
| [Mail](#mail) | Google Workspace, Microsoft 365 | others |
| [Notify](#notify) | Slack | others |

## Identity

OpenID Connect sign-in with per-provider presets; see
[core](../core/spec.md#sign-in).

The presets (discovery URL, pinned issuers, scopes) live in Sync
(`parishkit.sync.accounts.providers`), not in shared code. Sync is the only
product that signs people in this way, and the presets are tied to its
allauth set-up and its stored identity bindings. Moving them out now would
add an interface with a single user. They move to shared code when a second
product needs OIDC sign-in.

## FileUpload

Look up, find and replace files in a drive, including Google Shared Drives.
Used by the [ministry rosters](../ministry-rosters/spec.md) module.

- **Interface:** `parishkit.upload.base.FileUpload`, with only what the
  rosters need:
  - `lookup` returns a file's current title, for the `DriveFileRef` picker
    and rename detection, and whether it is a spreadsheet the account can
    replace and rename. The rosters check every target this way before
    replacing any, as the CLI tool's preflight does.
  - `search` finds files by title for the picker: Shared Drives included,
    paged, newest first, optionally spreadsheets only. Matching is the
    drive's own title search (Google Drive matches the start of words). It
    says when Drive could not search everywhere.
  - `replace_spreadsheet` replaces an existing spreadsheet's contents with
    a generated `.xlsx` and sets its title.
  - Failures are back-end neutral: `FileMissing` (a broken reference) or
    `UploadError`.

  There are no create, folder, trash or resumable-upload operations: the
  rosters only replace spreadsheets an administrator chose.
- **Google Drive back-end:** `parishkit.upload.google_drive`, built on the
  `parishkit.google.drive` helpers that `pk-create-ps-ministry-rosters`
  uses. Both therefore send the same Drive requests, with
  `supportsAllDrives` on every call. Those helpers keep their behavior;
  `search_files` is new.
- **Stewardship's off-site backup client** (`stewardship/backup_drive.py`)
  stays separate and untouched. Its budgets, resumable uploads and checksum
  checks are backup-only, and production backup code is not changed for
  Sync. Merging the two Drive clients is revisited only if Sync ever needs
  large or resumable uploads.

## Mail

- **One core send-email service.** Every module that sends email (change
  notifications, the unsubscribed report, and any future module) calls the
  core service through `ctx.mail` (see [jobs](../jobs/spec.md#module-api)).
  The core routes each message to whichever Mail back-end the administrator
  configured: Google Workspace, Microsoft 365, or a future back-end. Modules
  never import or call a provider directly, so a new back-end needs no
  module changes.
- **Today's back-end is Google Workspace alone**
  (`parishkit.sync.mail`, [#2468](https://github.com/epiphany40223/parishkit/issues/2468)).
  Microsoft 365 is offered only once somebody has tried it with a real
  account.
  - One account sends everything: the credential in the core's slot `mail`, a
    Google service account. The mailbox that it acts as is the sender, so no
    address is typed in Settings. The name in front of it is a setting.
  - **From a module's job** a message that surely wasn't sent is tried again
    for up to a minute, and one that was perhaps sent never: a second copy to
    a ministry's leaders is worse than none, and the run says so. That holds
    within one run of the job. One that is stopped during a send logs that the
    email was perhaps sent, and it can run again from its start. So a module
    notes in `ctx.state` what an email reports before it sends it. After a
    message that came to nothing in its minute, the next ones get one try each
    until one gets through. A message goes to at most 50 addresses, and one job
    sends at most 300 in a run, so that a mistake can't write to the whole
    parish (the Administrator, 2027-01-02). A Preview shows both.
  - **The test message** of Settings goes to the signed-in administrator
    alone, within 15 seconds, and one at a time. That is less than gunicorn's
    `graceful_timeout`, so that a stop of Sync can wait for it. The portal
    sends it, in a thread of its own. It is audited as `mail.test`, with its
    outcome.
  - **`ctx.mail` has no hidden recipients** while the back-end refuses them: a
    module's author sees that at once, and not in a run.
  - The log says how many addresses an email went to, or why it failed. It
    never has an address, a subject, or a word of Google's.
- **Back-ends** build on the shared `parishkit.email` providers, with
  credentials from the credential store. They are tested with fake HTTP in
  normal CI, plus a human-run smoke test. A back-end is **not offered** in
  setup or settings until it is implemented and tested.
- **What a back-end is:** a `parishkit.email.base.EmailProvider`. Its
  `send(message, dry_run=False)` takes a provider-neutral `Email` (text
  and/or HTML, attachments, inline images, cc, bcc) and either sends it or,
  with `dry_run`, only builds it. The core service (#2214) chooses the
  provider and passes credentials as values from the credential store,
  never files.
- **Google Workspace** (`parishkit.email.gmail_api.GmailProvider`): the Gmail
  API's `messages.send`, as the mailbox that the service account acts as. It
  needs the Gmail API turned on, and domain-wide delegation for `gmail.send`
  alone, with which a key can send as a mailbox of the domain but read none.
  - It is a back-end of its own beside `google_workspace`, which the CLI tools
    keep. That one goes by SMTP, which needs a permission that opens every
    mailbox and a port that some hosting companies block, and it has no time
    limit.
  - **One try within 30 seconds,** the request for a token included: a timer
    ends the connection, and without one nothing is sent. Only looking up names
    (DNS) stands outside this limit. Nothing waits and nothing is tried again, but for a token that Google
    no longer accepts, which is renewed once. The caller decides the rest.
  - **Every failure is a `GmailError`** with a fixed text and a `code`, without
    an address, the key, or a word of Google's. `perhaps_sent` is true only for
    `delivery_unknown`: the request may have left, and no clear answer came (a
    lost connection, 408, any 5xx, or a 2xx other than 200). In every other case
    the message was not sent. `throttled` has `retry_after`, a day at most.
  - **A name from outside can't redirect a message.** Google goes by the
    message's own headers alone. So each entry gives exactly one plain ASCII
    address, alone or as `Name <address>`, with quotes around a name that has a
    comma. The finished message is read again before it is sent, and goes to
    exactly those who were asked for. Anything else is refused.
  - **No hidden recipients (`Bcc`) yet.** They are refused until a real message
    has shown that Google takes them out of what the others get; only the smoke
    test can switch them on. A message may have about 3.5 MB.
  - A proxy in the server's environment (`HTTPS_PROXY`) is used, as by the
    [lookups](../modules/spec.md#lookups), if its address begins with `http://`.
  - Smoke test: `scripts/smoke-tests/gmail-send-only.py`.
- **Microsoft 365** (`parishkit.email.ms365.MS365Provider`): Graph
  `sendMail` as the sender's mailbox, with an app-only token from the
  client-credentials flow (plain HTTPS, no Microsoft library). The app needs
  the Mail.Send application permission. Graph's JSON message has one body,
  so HTML wins over the text alternative. Requests are limited to about
  4 MB in all. Only throttling (429, 503) is retried, honouring
  `Retry-After`, so a message is never sent twice. A longer wait, or
  throttling that outlasts the retries, is handed to the caller
  (`throttled`, with `retry_after`). A connection lost mid-send, or a
  server error other than 503, is reported as `delivery_unknown` and
  never repeated. Display names are allowed: the
  bare address names the mailbox. The CLI tools'
  `provider_from_config` still refuses `ms365`; they are retired by #2227.
  Smoke test: `scripts/smoke-tests/ms365-email.py`.
- **No mail from dry runs:** a Preview run sends no notifications; it shows
  what it would have sent. The shared providers have no Testing-mode
  recipient redirect (that lives in Stewardship-specific code), so Sync
  does not promise one. The mail settings page's "send a test message"
  sends only to the signed-in administrator.

## Notify

Operational alerts (failed runs, broken references, credential refresh
failures, low disk, update outcomes) at a configured minimum level.

- **Interface:** `parishkit.notify.base.Notifier` sends one plain-text
  message and raises on failure; it names its service and destination for
  diagnostics, never a secret. The Slack back-end is
  `parishkit.notify.slack.SlackNotifier` (bot token and channel). An optional
  `timeout` limits each wait for Slack; without one it is `slack_sdk`'s
  default, as for the CLI tools.
- **CLI tools:** their Slack notifications now go through this interface
  (`parishkit.logging.NotifierLogHandler`) with unchanged behavior: same
  options and levels, same message text, same failure warning. The minimum
  level stays with the caller (the logging handler's level for the CLI
  tools, a core setting for Sync).

## Extraction rules

- Each extraction is its own small change.
- Anything Stewardship uses keeps identical behavior and gets
  Stewardship-side review.
- Tracking: [#2218](https://github.com/epiphany40223/parishkit/issues/2218).

## Rejected approaches

- **Gmail by SMTP for Sync:** see [Mail](#mail). The old permission stays with
  the CLI tools until they are retired (#2227).
- **Extracting FileUpload from Stewardship's `backup_drive.py`:** it would
  move production backup code and its timeout and budget handling into
  shared code, which needs byte-identical equivalence work and Stewardship
  review. Yet the rosters use none of that: they only replace existing
  spreadsheets, which the roster CLI's helpers already do.
