# ParishKit Sync — Credentials tasks

Implementation tasks for the [credentials spec](spec.md), tracked in
[#2213](https://github.com/epiphany40223/parishkit/issues/2213) (epic
[#2205](https://github.com/epiphany40223/parishkit/issues/2205)). The work
lands as five pull requests, one per phase. Every pull request but the last
says `Refs #2213`; the last says `Closes #2213`.

Status marks: `[ ]` pending, `[x]` done, `[!]` blocked, `[~]` partial,
`[-]` skipped.

## Design decisions

- **Key files:** one file per key in the keyring directory, named
  `<key ID>.key` and holding the key as one line of base64 (32 random
  bytes), so `sudo cat` prints what goes into the password manager. Key IDs
  are `sync-` plus the creation time in UTC (`sync-20261130T071500Z`), so
  the newest key sorts last and file times never matter.
- **Keyring location:** the bootstrap key `keyring_dir`, default
  `$PARISHKIT_ROOT/credentials/sync-keys`, outside the data volume. The web
  app opens it read-only and never writes, replaces or removes a key.
- **Permissions:** a key file that is group- or world-accessible, or not a
  regular file, is refused, and the error names the file and the expected
  mode (0400). A group- or world-writable keyring directory is refused the
  same way.
- **Encryption:** AES-256-GCM from `cryptography` (already a dependency),
  modelled on Stewardship's `GeneralKeyring` but not imported from it (the
  import boundary). A fresh random 96-bit nonce for every encryption. The
  associated data is a length-delimited pack of a version tag, the key ID
  and the credential's internal name, so a ciphertext copied to another
  credential, or relabelled with another key ID, fails to decrypt. The
  internal name is an immutable slug (such as `identity.client_secret`);
  anything an administrator can edit, such as a display label, is a separate
  field outside the associated data.
- **Failures:** every decryption failure (unknown key, tampering, a copied
  ciphertext) raises one generic error that carries no ciphertext, key,
  plaintext or name.
- **Slots:** a slot binds to a credential, and several slots can share one
  credential, so the binding lives in its own table and never touches the
  ciphertext.
- **Rotation:** Sync encrypts with the newest key. When it starts it
  re-encrypts, in a background thread, every record that uses an older
  key, one record per transaction. Credentials are few, so this finishes in
  seconds; the Credentials page shows the counts per key while it runs.

## Tasks

- [x] **1** Encrypted store and keyring (`pr/sync-credentials-store`, Refs #2213)
  - [x] **1.1** `secrets/crypto.py`: `Key` (material kept out of `repr`), `Keyring` (newest key encrypts, every key decrypts), `encrypt`/`decrypt` with the associated data above and the generic error. Tests: round trip; a unique nonce on every call; a copied ciphertext, a changed key ID and any flipped byte are refused; no key or plaintext in `repr`, `str` or the error, in raw, base64, base64url and hex form.
  - [x] **1.2** `secrets/keyring.py`: the read-only loader for `keyring_dir` (the new bootstrap key, with its `--keyring-dir` option and `PARISHKIT_ROOT` default), with the permission and format checks above. Tests (in the Sync CI job, on Linux and not as root; also run locally in the Linux image as user 10001 with a read-only root and a `noexec` `/tmp` before the PR): modes 0400 and 0600 load; 0440, 0404, 0640 and a group-writable directory are refused with the path and the expected mode; a malformed or short key is refused without echoing it.
  - [x] **1.3** The `Credential` model (name, kind, key ID, nonce, ciphertext, who set it and when) and `put`/`get`/`is_set` on it. With no keyring, `put` refuses and names the host command that creates a key. Values are never logged, audited or shown in `repr`.
  - [x] **1.4** Migrate `PlaintextSecretStub` rows into `Credential` and drop the stub model and table. A migration that finds stub rows but no key refuses and names the host command, so no value is lost. Tests: a data-migration test from the stub migration, and the refusal.
  - [x] **1.5** `escrow_keys()` returns the keyring's keys (ID, path, fingerprint, host command; never the key). `parishkit-sync --keyring-dir DIR create-key` (options come before the command), run on the host by the installer as the account Sync runs as, writes a new key file at mode 0400 and refuses to overwrite one.
  - [x] **1.6** Update the core tasks' seams table, this spec (key file format, location, associated data, recent sign-in of 5 minutes) and the deployment spec's installer step.
- [x] **2** Credential slots, the API #2216 uses (`pr/sync-credentials-slots`, Refs #2213)
  - [x] **2.1** The `SlotBinding` model (module, slot, credential) and the slot API in `parishkit.sync.secrets.slots`, as agreed with #2216: `Slot(kinds, label, required)`, a frozen dataclass that manifests import (this package never imports the module framework at import time); `status(module, slot) -> SlotStatus` with `state` one of `not_set`, `valid`, `expiring`, `refresh_failed`, `unreadable` (added with #2216's agreement), plus the credential's label, its expiry and whether it was checked; `binding_url(module, slot)`, the Credentials page address that #2216's module page links to; `choices`, `bind` and `unbind` (audited without values) for the Credentials page; and `value_for(module, slot)` for jobs only. Slots come from `parishkit.sync.modules.registry.get(name).credentials` (read with a `{}` default until #2216's hooks slice adds it; an unknown module raises the registry's `LookupError`, an unknown slot `UnknownSlot`), and a module's enabled state from `parishkit.sync.modules.storage.is_enabled(name)`, both imported lazily. Tests use a fake registry until #2216's lands.
  - [x] **2.2** Kinds with their own value shapes: API key, Google service-account JSON with a delegated subject, OAuth client and tokens, Slack token. Each kind can name a provider check that a new or replaced value must pass before it is saved; the providers' issues (#2219–#2224) supply the checks. A failed check refuses the save and keeps the old value. A kind with no check yet saves without one, and the credential's status reads "Not checked" until a check passes. Tests pin all three cases.
- [x] **3** Host key commands and rotation (`pr/sync-credentials-rotation`, Refs #2213)
  - [x] **3.1** `parishkit-sync rotate-key`: adds a new key, requires confirming that it is escrowed, and says to restart Sync. `parishkit-sync delete-key KEY_ID`: refuses the newest key and any key a record still uses, warns which backups it would make unreadable, and requires typing the key ID. Each is audited (`host`).
  - [x] **3.2** Background re-encryption at start, one record per transaction, audited at start and finish, with counts per key for the page.
- [x] **4** Mandatory escrow (`pr/sync-credentials-escrow`, Refs #2213)
  - [x] **4.1** The wizard's escrow step requires the tickbox; with no key it refuses and names the host command, instead of continuing.
  - [x] **4.2** Escrow is recorded per key ID and fingerprint (`EscrowConfirmation`; `secrets.unescrowed()` and `confirm_escrow()`, audited as `keyring.escrow_confirmed` without key material). The wizard's tickbox records it for each key shown, and `rotate-key` records it for the new key, in the transaction that publishes it, because the typed key ID is the confirmation. Any key without a recorded escrow, whether from an install that finished setup before this issue, a key added on the host another way, or a key file replaced under the same ID, gets a blocking notice on every signed-in page until an administrator confirms it in place. The notice shows the path, ID, fingerprint and host command, never the key. The no-render test covers the notice.
- [x] **5** The Credentials page, in two pull requests: 5a, the read-only page and binding (`pr/sync-credentials-page`, Refs #2213), then 5b, the credential actions (Closes #2213)
  - [x] **5.0** Show a stale binding (a credential of a kind its slot no longer accepts, which `status` reports as `not_set`) with that reason, so the administrator can see why the slot needs a new credential (agreed with #2216). `SlotStatus.stale_kind` carries the bound kind.
  - [x] **5.1** The page per the [UI spec](../ui/spec.md#credentials) (5a): the slots table (the core's `parishsoft` slot first, then each module's) with binding in place in a dialog; stored credentials with their facts, fingerprint, key ID and last use, and the secrets with no module kind listed read-only; encryption keys with counts, retired keys, unreadable records and re-encryption progress read from the database (with Refresh until #2460). Back end: the core slot (`slots.CORE`, a name no module may take), `Credential.last_used_at` (set by `value_for` at most once a minute, best effort), `reencrypt.progress()`, `Kind.identity` for the fingerprint and the `Kind.connect_url` hook.
  - [x] **5.2** (5b) Add credential, Replace (with the kind's provider check), Delete (refused, with the reason, while an enabled module or the core uses it; the dialog names the slots), Reveal (on the credential's own page only, within 5 minutes of a fresh authentication at the provider through a step-up sign-in, a step-up later removed by #2484 per SEC-R-001; not for OAuth clients), each audited, and Reconnect for a kind with a `connect_url`.
  - [x] **5.3** Browser and axe tests (the `sync-browser` job), and the leak test over the page in every encoding: 5a's page, regions and binding; 5b's pages, forms, dialogs and answers, with the Reveal answer holding exactly its value.
