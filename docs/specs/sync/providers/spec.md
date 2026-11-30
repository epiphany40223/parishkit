# ParishKit Sync — Providers

Provider interfaces let Sync use different back-ends for the same job.
Overview: [Sync spec](../spec.md).

Each provider is an interface in shared code (`src/parishkit/`, outside
`sync/` and `stewardship/`) with one module per back-end, following the
existing `parishkit.email` `EmailProvider` pattern. Back-ends are chosen in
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

## FileUpload

Create, update and look up files in a drive, including Google Shared Drives.
The Shared Drive handling is extracted from Stewardship's
`backup_drive.py` without changing Stewardship's behavior. Used by the
[ministry rosters](../ministry-rosters/spec.md) module.

## Mail

- **One core send-email service.** Every module that sends email (change
  notifications, the unsubscribed report, and any future module) calls the
  core service through `ctx.mail` (see [jobs](../jobs/spec.md#module-api)).
  The core routes each message to whichever Mail back-end the administrator
  configured: Google Workspace, Microsoft 365, or a future back-end. Modules
  never import or call a provider directly, so a new back-end needs no
  module changes.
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
  `parishkit.notify.slack.SlackNotifier` (bot token and channel).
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
