# ParishKit Sync — Credentials

How Sync stores, binds, refreshes and shows the credentials modules use.
Overview: [Sync spec](../spec.md).

## Storage

- Each credential is one SQLite record encrypted with **AES-256-GCM**, with
  a fresh random 96-bit nonce for every encryption.
- Each record carries a key ID, so keys can rotate.
- The credential's immutable internal name (a slug such as
  `identity_provider.client_secret`) is bound in as associated data, with
  the key ID and a format version, so encrypted values cannot be swapped
  between records or relabelled with another key. Anything an administrator
  can edit, such as a display label, is a separate field outside it.
- Every failure to decrypt (a missing key, an altered record, a record
  copied from another credential) gives the same error, which names no key,
  value or credential.
- Metadata stays in clear text: kind, scopes, who set it and when, last used,
  expiry and a fingerprint.

## Master key

- The installer generates a random 256-bit key into a **keyring directory**
  on the host (for example `/etc/parishkit-sync/keys/`) with
  `parishkit-sync create-key`, and mounts that directory into the container
  **read-only as a secret**. The web app can read keys but never write,
  replace or remove them.
  - Each key is one file, `<key ID>.key`, holding the key as one line of
    base64, so `sudo cat` prints what goes into the password manager.
  - Key IDs are `sync-` plus the creation time in UTC (for example
    `sync-20261130T071500Z`). The newest ID encrypts new writes; every key
    decrypts.
  - Key files must be mode 0400 (0600 is accepted). A key file the group or
    others can access, or a directory they can write, is refused with the
    file's path and the expected mode. So is a key file that is a symbolic
    link, one the account running Sync cannot read, or a key file or
    directory another account (other than root) owns. Run as root on a
    keyring Sync's account owns, `create-key` gives the new file to that
    account. Forms and the escrow
    step show the problem; they never fail with a server error.
  - Sync reads the directory from the bootstrap key `keyring_dir` (default
    `$PARISHKIT_ROOT/credentials/sync-keys`, or `--keyring-dir`). When it
    runs in a container, `keyring_host_dir` names the same directory on the
    host, for the command the escrow step shows.
  - With no key, storing a credential is refused, naming the command that
    creates one; a credential is never stored unencrypted.
- The key lives outside the data volume, so a copy of the database alone
  cannot be decrypted.
- **Escrow is mandatory.** A database backup is useless without the keys,
  so each key must be saved outside Sync (for example in the parish
  password manager), and Sync records that per key ID, with the key's
  fingerprint.
  - The setup wizard's escrow step requires its tickbox and records
    escrow for each key it showed. With no key it refuses, naming
    `parishkit-sync create-key`, and setup cannot go on.
  - `rotate-key`'s typed key ID is the escrow confirmation for the new
    key, recorded with its publication.
  - Any other key without a recorded escrow (on an install that finished
    setup before escrow was recorded, or a key added on the host some other
    way, or a key file replaced under the same ID) gets a blocking notice
    on every signed-in page until an administrator confirms it
    ([Sync UI spec](../ui/spec.md#syncs-layer)). The notice shows the
    path, ID, fingerprint and host command, never the key.
  - Each confirmation is audited (`keyring.escrow_confirmed`) with the key
    IDs and fingerprints only.
- **Rotation** is a **host-side** command, like
  [recovery](../core/spec.md#host-side-recovery). The Sync container
  mounts the keyring read-only, so the administrator runs these commands
  on the host in a one-off container of the same image, as Sync's account,
  that mounts the data volume and the keyring read-write; the deployment
  documentation gives the exact command
  ([#2225](https://github.com/epiphany40223/parishkit/issues/2225)):
  1. `parishkit-sync rotate-key` writes a new key under a pending name that
     Sync ignores, and prints its key ID, its fingerprint and the command
     that shows it. Only once the administrator types the key ID,
     confirming it is escrowed, is the key put in place; otherwise the
     pending key is removed and nothing changes. A key is therefore never
     used before it is escrowed. A key that would not be the newest (the
     clock is behind, or someone else rotated meanwhile) is refused. The
     command then says to restart Sync.
  2. New writes use the newest key at once. At each start, Sync
     re-encrypts every record still on an older key in the background, one
     record per transaction; a record saved meanwhile keeps its new value,
     and one it cannot read is left as it is and counted. The start and the
     finish are audited with counts per key. The Credentials page shows the
     key IDs in use and how many records each holds.
  3. The old key is then **retired, not deleted**: it stays in the keyring
     for decryption only, because retained database backups and the
     updater's rollback snapshot may still hold records encrypted with it.
     Key files are tiny. `parishkit-sync delete-key KEY_ID` deletes a
     retired key: it refuses the newest key and any key a stored credential
     still uses, warns which backups would become unreadable, and requires
     the key ID to be typed. Escrow covers every key in the keyring, not
     just the newest.

  The UI shows rotation status but cannot start or finish a rotation.
  Every use of either command, refused ones included, is audited (actor
  `host`) and sends a notification. Publishing or deleting a key happens
  in one write transaction with its audit record, holding the database's
  write lock, and every credential write chooses its key inside its own
  transaction: no credential can be written with a key as it is deleted,
  and if the database cannot be written, the keyring is not changed.
  Before deleting a key, `delete-key` flushes the database to disk (a full
  checkpoint), so a power cut cannot bring back records that need it.
- Anyone with root on the host can read the key and the credentials. That is
  accepted; host access is treated as already compromised.

## Slots and binding

- Modules declare named **credential slots** in their manifest (for example
  `parishsoft`, `google.directory`, `constant_contact`); see
  [modules](../modules/spec.md#manifest).
- The administrator binds each slot to a stored credential. One credential
  can serve several slots (for example one Google service account).
- Config never contains secrets.
- The API, in `parishkit.sync.secrets.slots` (agreed with
  [#2216](https://github.com/epiphany40223/parishkit/issues/2216)):
  - Manifests declare `credentials = {"name": Slot(kinds, label,
    required)}`; a slot names the kinds that can fill it.
  - `status(module, slot)` gives a module page the slot's state, the bound
    credential's label, its expiry and whether a provider check has passed,
    never a value. The state is one of:
    - `not_set`: nothing is bound, or the bound credential is of a kind
      the slot no longer accepts (after a module update); no credential is
      named;
    - `valid`;
    - `expiring`: it stops working within 7 days unless an administrator
      acts (for OAuth, the refresh token's expiry when the provider has
      one, never the access token's, which the core refreshes);
    - `refresh_failed`: a refresh failed, or that expiry has passed;
    - `unreadable`: stored, but its master key is lost or replaced, so the
      fix is to restore the key or replace the credential;
    - `not_authorized`: an OAuth client the provider has not authorized
      yet.
  - `binding_url(module, slot)` is the Credentials page address the module
    page links to.
  - `choices`, `bind` and `unbind` serve the Credentials page; binding and
    unbinding are audited with names only.
  - `value_for(module, slot)` is for that module's jobs. It refuses with one
    error naming the module and slot when the module is disabled, the slot
    is not bound (or bound to a kind it no longer accepts), or the
    credential cannot be read or is not authorized yet.
  - An unknown module or slot is a `LookupError`.

## Kinds

- API keys (ParishSoft): one token.
- Google service-account JSON plus a delegated subject (the address it acts
  as). Pages show the service account's address and the subject, never the
  private key.
- OAuth client and tokens (Constant Contact; the identity provider's client).
  The client ID and secret are entered; the tokens and their expiry arrive
  when the provider authorizes Sync.
- Slack token (`xoxb-` or `xoxp-`).

Each kind lists the fields the Credentials page asks for and checks their
shape before anything is stored; a refusal names the field and never
repeats the value. Replacing an OAuth client's secret keeps its
authorization; a different client ID must be authorized again. A provider
check that fails on its own (a network error, a bug) is a refusal asking
to try again; its error is logged by type only, since it may hold the
value. Each credential has an internal name, which never
changes and is bound into its ciphertext, and a label the administrator
can edit.

## Refresh

The core refreshes OAuth access tokens before they expire and stores the new
tokens. A refresh failure raises an alert and fails the dependent steps
loudly.

## Display and reveal

- The UI shows metadata only by default.
- **Reveal** requires a sign-in within the last 5 minutes and writes an
  audit record.
- **Replace** checks the new value with its provider when the kind has a
  check: a failed check refuses the save and keeps the old value. A kind
  with no check yet saves without one, and the credential's status reads
  "Not checked" until a check passes. Each module's issue supplies its
  kind's check.
- Setting, replacing, revealing and deleting a credential are all audited
  (see [logging](../logging/spec.md#audit)).

## Shared code

One encryption helper, shared with Stewardship if it fits without changing
Stewardship's behavior (Stewardship's general-encryption key handling is the
prior art). Sync's helper is modelled on it but separate for now, because
Sync cannot import Stewardship code;
[#2470](https://github.com/epiphany40223/parishkit/issues/2470) tracks
extracting one shared helper.

## Rejected approaches

- **External KMS or Vault:** it still needs a host credential to unlock it,
  so on a single VM it adds cost without protecting against root.
- **Credentials as files on disk** (the legacy layout): hard to manage from
  the UI, and readable by anything that can read the data volume.
