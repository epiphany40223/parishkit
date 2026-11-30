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
     finish are audited with counts per key; a run that an error stops
     part-way still audits its finish, as failed. The Credentials page
     shows the key IDs in use and how many records each holds, and the
     progress: records on the newest key out of all records. It reads the
     progress from the records' key IDs, whether they decrypt (the page
     decrypts each record once, for its fingerprint), the keyring and the
     audit trail, never from one process's memory, because Sync runs
     several worker processes. Records that can never move (their key is
     gone, their key ID is malformed, or they do not decrypt with a key the
     keyring holds because they were altered or copied) are counted
     separately, as "can't be read", and never keep the page showing a
     re-encryption in progress. The page shows "re-encrypting" only while
     records that can move remain and the newest key's latest
     re-encryption start is not followed by a finish. Records that can
     move with no start audited yet, or still left after a finish, show
     as "waiting for a restart".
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
- Sync itself owns slots too, under the owner name `core`, which no module
  may take: today one, `parishsoft` (API key), the ParishSoft connection.
  They are declared by the credential store, not a manifest, and the core
  is always on.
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
      named, but the status carries the bound credential's kind, so the
      Credentials page can say why the slot needs another one;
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
    credential cannot be read or is not authorized yet. Each value it hands
    over records the credential's **last used** time, at most once a
    minute. That record is best effort: a database error is logged without
    the value or name and dropped, and outside a transaction it waits at
    most a moment for the write lock, so a job's read never fails or waits
    because of it.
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
repeats the value. A kind may also offer a **connect** flow (the OAuth
Connect and Reconnect that send the administrator to the provider); none
does yet, and
[Constant Contact](https://github.com/epiphany40223/parishkit/issues/2221)
adds the first. Replacing an OAuth client's secret keeps its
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

- The UI shows metadata only by default: the label, kind and the kind's
  safe facts (a service account's address, an OAuth client's ID), who set
  it and when, when a job last used it, its fingerprint and the key ID
  that encrypts it.
- The **fingerprint** is `SHA256:` and the first and last four hex digits
  of the SHA-256 of the value, computed when the page is drawn (nothing
  more is stored). Every stored value is a machine-generated secret, so 32
  bits of its hash reveal nothing usable. An OAuth client is fingerprinted
  by its client ID and secret only, since its tokens change at every
  refresh. A credential that cannot be read shows "Unreadable" instead.
- Secrets stored by Sync itself rather than for a slot (the sign-in
  client secret, which Settings changes) are listed read-only, with where
  to change them, and are never offered for a slot or an action there.
- **Reveal** is offered only on the credential's own page, and only for
  a module credential whose kind allows it.
  - It requires a fresh authentication at the identity provider within
    the last 5 minutes, not merely a sign-in. Otherwise the page offers
    "Sign in again to reveal": a link to the sign-in page with `next=`
    set to the credential's page (checked as a path on this site, as for
    every sign-in) and `reauth=1`. The page keeps `form-action 'self'`.
  - That step-up sign-in always asks for `max_age=0`. It also sends
    `prompt=login` to Microsoft Entra; Google keeps
    `prompt=select_account`, since Google documents only `none`, `consent`
    and `select_account`. Whether a sign-in is a step-up, and its `next`,
    are kept server-side in the sign-in's one-use state, never read from
    the callback's address.
  - Reveal opens only when the step-up's ID token, after the usual checks
    (signature, nonce, issuer, audience), carries an `auth_time` within the
    last 5 minutes (60 seconds of clock skew allowed). That time, and
    nothing else, is what Reveal checks; neither an ordinary sign-in nor
    the session's sign-in time opens it. If `auth_time` is missing or too
    old, the sign-in still succeeds, Reveal stays closed, and the page
    says "Your sign-in provider didn't confirm a fresh sign-in, so Reveal
    is unavailable. Use Replace to set a new value."
  - An ordinary sign-in is unchanged: no `max_age`, `prompt=select_account`.
  - Whether a real provider honours this is checked by a person on a real
    tenant of each provider; tests use a fake provider. Google: it asks for
    the password again and returns a fresh `auth_time`. Microsoft Entra:
    with `prompt=login` it asks for the password again and returns a fresh
    `auth_time` once the app registration enables that optional claim
    ([Sign-in](../core/spec.md#sign-in)). On an Entra install, the page
    follows the "didn't confirm" sentence with a hint that the app
    registration may need the `auth_time` optional claim.
  - Revealing is a POST, never a GET. The value travels only in that
    request's answer, which is marked `no-store`; it is never in the
    page's HTML, an address or a log. It is refused during an update
    (503).
  - The page shows it in a read-only masked field with Show/Hide, and
    clears it when the person leaves the page, when the page comes back
    from the browser's back/forward cache, and after 60 seconds. Nothing
    of the value stays in the page, and an answer that arrives after it
    was cleared is dropped.
  - An OAuth client is never revealed, neither its secret nor its tokens;
    its page says so and points to Replace. Nor is a secret with no module
    kind.
  - Every attempt is audited (`credential.revealed`), a refusal with its
    reason, never the value. A reveal is not a use: **last used** is not
    changed.
- **Add** and **Replace** each have a page with one form built from the
  kind's fields. A secret field is a masked password input that is never
  filled back in; the label and the non-secret fields are kept when a
  save is refused.
  - **Replace** checks the new value with its provider when the kind has a
    check: a failed check refuses the save and keeps the old value. A kind
    with no check yet saves without one, and the credential's status reads
    "Not checked" until a check passes. Each module's issue supplies its
    kind's check.
  - A Replace based on a credential replaced or deleted after the page
    loaded is refused as out of date
    ([UI-R-004](../../ui-conventions/spec.md#pages-and-navigation)). The
    check runs again inside the write transaction, after the provider
    check.
- **Delete** is refused while a slot whose owner is on uses the
  credential: a module that is enabled, or one of the core's slots, which
  are always on. The refusal names who uses it. Slots of modules that are
  off are unbound in the same transaction as the delete; turned on later,
  such a module's slot reads `not_set`.
- **Reconnect** appears only for a kind whose connect hook gives an
  address.
- Setting, replacing, revealing and deleting a credential are all audited
  (see [logging](../logging/spec.md#audit)), refused attempts at Delete
  and Reveal too, with names and labels only. `credential.deleted` lists
  each slot it unbound, by module and slot name.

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
