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
- **Back-ends** build on the shared `parishkit.email` providers. The
  Microsoft 365 back-end is a placeholder today (its `send` raises
  `ConfigError`); it is implemented in
  [#2218](https://github.com/epiphany40223/parishkit/issues/2218) with
  Microsoft Graph `sendMail` and app-only credentials from the credential
  store, tested with fake HTTP in normal CI plus a human-run smoke test. A
  back-end is **not offered** in setup or settings until it is implemented
  and tested.
- **No mail from dry runs:** a Preview run sends no notifications; it shows
  what it would have sent. The shared providers have no Testing-mode
  recipient redirect (that lives in Stewardship-specific code), so Sync
  does not promise one. The mail settings page's "send a test message"
  sends only to the signed-in administrator.

## Notify

Operational alerts (failed runs, broken references, credential refresh
failures, low disk, update outcomes) at a configured minimum level. The Slack
code that lives in `parishkit.logging` and `parishkit.cli` today moves behind
this interface.

## Extraction rules

- Each extraction is its own small change.
- Anything Stewardship uses keeps identical behavior and gets
  Stewardship-side review.
- Tracking: [#2218](https://github.com/epiphany40223/parishkit/issues/2218).

## Rejected approaches

- **Extracting FileUpload from Stewardship's `backup_drive.py`:** it would
  move production backup code and its timeout and budget handling into
  shared code, which needs byte-identical equivalence work and Stewardship
  review. Yet the rosters use none of that: they only replace existing
  spreadsheets, which the roster CLI's helpers already do.
