# ParishKit Sync — Core tasks

Implementation tasks for the [core spec](spec.md), tracked in
[#2212](https://github.com/epiphany40223/parishkit/issues/2212) (epic
[#2205](https://github.com/epiphany40223/parishkit/issues/2205)). The work
lands as three pull requests, one per phase. Visual design belongs to
[#2436](https://github.com/epiphany40223/parishkit/issues/2436); templates
here are minimal, unstyled placeholders.

Status marks: `[ ]` pending, `[x]` done, `[!]` blocked, `[~]` partial,
`[-]` skipped.

## Layout

New code lives in `src/parishkit/sync/` and its tests in `tests/sync/`. Sync
never imports `parishkit.stewardship`.

| Path | Holds |
|---|---|
| `src/parishkit/sync/settings/` | `base` (environment-driven, runnable) and `test` |
| `src/parishkit/sync/runtime.py` | Bootstrap file: paths and network trust |
| `src/parishkit/sync/proxy.py` | Forwarded-header trust middleware |
| `src/parishkit/sync/maintenance.py` | Maintenance barrier state and middleware |
| `src/parishkit/sync/cli.py` | The `parishkit-sync` console entry point |
| `src/parishkit/sync/gunicorn_conf.py` | Single-worker gunicorn configuration |
| `src/parishkit/sync/core/` | Django app: health, page shell, core settings (`CoreSettings`) |
| `src/parishkit/sync/accounts/` | Django app: allowlist, identity provider, sign-in, sessions |
| `src/parishkit/sync/audit/` | Django app: the audit seam's minimal table |
| `src/parishkit/sync/setup/` | Django app: setup token, wizard, and the `setup` and `recover` host commands |

## Runtime configuration

Administrator settings live in SQLite. What must be known before the
database opens lives in a small bootstrap YAML file, loaded through
`parishkit.config` by `parishkit.sync.runtime`:

| Key | Default | Purpose |
|---|---|---|
| `data_dir` | `$PARISHKIT_ROOT/sync` | Data volume |
| `database` | `<data_dir>/sync.sqlite3` | SQLite database |
| `secret_key_file` | `<data_dir>/secret_key` | Django signing key, created 0600 on first start |
| `maintenance_file` | `<data_dir>/maintenance` | Maintenance barrier flag, created and removed by the updater |
| `keyring_dir` | `$PARISHKIT_ROOT/credentials/sync-keys` | Credential master keys, outside the data volume (see [credentials](../credential-store/spec.md#master-key)) |
| `keyring_host_dir` | `keyring_dir` | The same directory's path on the host, for the escrow command |
| `static_root` | `<data_dir>/static` | Where `parishkit-sync collectstatic` puts the static files the proxy serves at `/static/` |
| `allowed_hosts` | none | The portal's DNS name(s) |
| `trusted_proxies` | none | Networks whose forwarded headers are trusted |
| `bind` | `0.0.0.0:8000` | gunicorn listen address (private network) |

`parishkit-sync collectstatic` must run before `serve`: production serves
hashed static names from a manifest in `static_root`, so `serve` refuses to
start (and `check --deploy` reports `sync_core.E001`) when the manifest is
missing or does not list `sync/sync.css`.

The file is `parishkit-sync --config`, else `$PARISHKIT_SYNC_CONFIG`, else
`$PARISHKIT_ROOT/config/sync.yaml` (`PARISHKIT_ROOT` falls back to
`/opt/parishkit`). Only the default location may be absent. Each path key
also has a `parishkit-sync` option (`--data-dir` and so on) that wins over
the file. Only `parishkit-sync migrate` creates the database file (setting
incremental auto-vacuum before anything else is written); every other
connection opens it `mode=rw`, so a lost data volume fails the health check.
Logs go to SQLite and, for errors and run summaries, to the console (see
[logging](../logging/spec.md#console-output)), so there is no log-file path.

## Seams for later issues

Each seam is one small, documented interface with a single call site, so
the later issue replaces the implementation without touching callers.

| Seam | Interface | Now | Owner |
|---|---|---|---|
| Audit | `parishkit.sync.audit.record(action, *, actor, target, outcome, details, module="")` | Append-only `AuditRecord` table, written in the caller's transaction (never queued); `module` feeds the Audit page's module filter. SQLite triggers refuse updates and deletes outside retention's gate ([logging](../logging/spec.md#audit)) | [#2215](https://github.com/epiphany40223/parishkit/issues/2215) |
| Logging | `logging.getLogger("parishkit.sync.<area>")`, with `parishkit.sync.logbook.context(module=, job=, run=, step=, source=)` and `extra={"fields": {...}}` | INFO and above queued to the `LogRecord` table, secret-named fields redacted; the console gets WARNING and above plus `extra={"console": True}` ([logging](../logging/spec.md#writing-log-records)) | [#2215](https://github.com/epiphany40223/parishkit/issues/2215) |
| Notify | `parishkit.sync.notify.send(level, subject, body)` | Logs at WARNING | [#2468](https://github.com/epiphany40223/parishkit/issues/2468) |
| Scheduler | `parishkit.sync.scheduler.start(worker)`, called once from gunicorn's `post_worker_init`, and `stop(normal=)` from its `worker_exit` | Starts the scheduler's thread in Sync's own container ([jobs](../jobs/spec.md#supervision)) | [#2214](https://github.com/epiphany40223/parishkit/issues/2214) |
| Maintenance | `parishkit.sync.maintenance.active()` | Flag-file check | [#2226](https://github.com/epiphany40223/parishkit/issues/2226) (updater writes/removes the file) |
| Identity client secret | `parishkit.sync.secrets.put(name, value)` / `get(name)` | Encrypted `Credential` records ([credentials](../credential-store/spec.md#storage)); the plaintext stub and its table are gone. Only `parishkit.sync.secrets` may import the model (a test enforces this); values never logged, rendered or audited | [#2213](https://github.com/epiphany40223/parishkit/issues/2213), done in its first PR |
| Key escrow | `parishkit.sync.secrets.escrow_keys() -> list[EscrowKey]`, `unescrowed()`, `confirm_escrow(keys, *, actor)` | The keyring's keys (ID, host path, fingerprint, host command; never the key) and which have a recorded escrow. The step requires the tickbox, refuses with no key, and records escrow per key; any key without one gets the escrow notice on every signed-in page | [#2213](https://github.com/epiphany40223/parishkit/issues/2213), done in its escrow PR |

## Tasks

- [x] **1** Skeleton: Django project, SQLite, proxy trust, maintenance, page shell (`pr/sync-core-skeleton`, Refs #2212)
  - [x] **1.1** Create `src/parishkit/sync/runtime.py`: load and validate the bootstrap file (see Runtime configuration) with `PARISHKIT_ROOT` defaults and command-line overrides; create the secret key (0600) on first use. Unit tests cover every default, override and malformed value.
    _Spec: ../spec.md#architecture, spec.md#process-model_
  - [x] **1.2** Create `src/parishkit/sync/settings/base.py` and `test.py`: SQLite with WAL, `synchronous=NORMAL`, `auto_vacuum=INCREMENTAL` (effective only on a new database, so it must be set before the first table), `transaction_mode=IMMEDIATE` and a busy timeout; Sync-specific cookie names (`pk_sync_session`, `pk_sync_csrf`, `pk_sync_language`); secure, HttpOnly, SameSite=Lax cookies; `production` settings from the installed bootstrap; `LoginRequiredMiddleware` so every page except health and sign-in needs a session. Tests pin the pragmas and cookie names.
    _Spec: spec.md#process-model, spec.md#sign-in_
  - [x] **1.3** Create `src/parishkit/sync/proxy.py`: middleware that keeps `X-Forwarded-Proto`/`X-Forwarded-Host`/`X-Forwarded-For` only when the peer address is inside `trusted_proxies`, and strips them otherwise, so `SECURE_PROXY_SSL_HEADER` and `USE_X_FORWARDED_HOST` are safe. Tests cover trusted, untrusted, IPv6 and malformed values.
    _Spec: spec.md#process-model, ../deployment/spec.md#https_
  - [x] **1.4** Create `src/parishkit/sync/maintenance.py`: `active()` (flag file present), a middleware that refuses state-changing requests (any non-safe method outside sign-in) with 503 and "An update is in progress", and a decorator for views that must also refuse. The health endpoint is always served and reports `maintenance: true`. Tests cover refusal, health and lifting.
    _Spec: ../deployment/spec.md#updater_
  - [x] **1.5** Create the `parishkit.sync.core` app: `/health` (JSON, no session, no database write), a minimal base template and placeholder pages for Dashboard, Modules, Runs, Logs, Audit, Credentials, Settings and About, plus a placeholder sign-in page. Tests: each page needs sign-in; health is public.
    _Spec: spec.md#pages_
  - [x] **1.6** Create `src/parishkit/sync/gunicorn_conf.py` (one `gthread` worker, bind from the bootstrap, no preload, no control socket, `post_worker_init` calls `scheduler.start()`), the no-op `parishkit.sync.scheduler` seam, `wsgi.py`, and the `parishkit-sync` entry point (`parishkit.sync.cli:main`: `serve` runs gunicorn in-process, anything else is a Django management command) in `pyproject.toml` `[project.scripts]`, with its `scripts/parishkit-sync/` wrapper. Tests pin `workers == 1` and the hook.
    _Spec: spec.md#process-model, ../jobs/spec.md#concurrency_

- [x] **2** Sign-in: OIDC, allowlist, verified identity, subject binding (`pr/sync-core-signin`, Refs #2212)
  - [x] **2.1** Create the `parishkit.sync.accounts` app with `AllowlistEntry` (normalized address, unique; bound issuer and subject, both empty until first sign-in; who added it and when; the Django user whose sessions it backs, deleted when the entry is removed or its binding reset) and `IdentityProvider` (kind `google` or `entra`, client ID, Entra tenant ID). No local passwords: an authentication backend that only restores sessions, never authenticates a password.
    _Spec: spec.md#sign-in_
  - [x] **2.2** Create the `parishkit.sync.audit` app and `audit.record(...)` seam (append-only), and the `parishkit.sync.notify.send(...)` seam.
    _Spec: ../logging/spec.md#audit_
  - [x] **2.3** Write the sign-in decision as pure functions (`accounts/identity.py`: `verify_id_token`, `identity_from_claims`) over the ID token and the configured provider, plus `signin.admit` for the allowlist and binding; each refusal is a reason code. Enumerate every refusal branch in this file before coding (see the table below).
    _Spec: spec.md#sign-in_
  - [x] **2.4** Wire allauth's generic OpenID Connect provider with Google and Entra presets (discovery URL `https://accounts.google.com` or `https://login.microsoftonline.com/<tenant>/v2.0`), PKCE, a one-use nonce, RS256-only signature verification against the provider's published keys even after a direct token exchange, the issuer pinned by the preset (never read from discovery), claims from the ID token only (no userinfo), and apps built in memory from `IdentityProvider` (never `SocialApp` rows). An adapter refuses signup and account linking; admission logs the user in directly and records the binding. Refusals are audited with issuer and subject only.
    _Spec: spec.md#sign-in_
  - [x] **2.5** Tests with fake signed ID tokens (a test RSA key and JWKS) for every branch in the table, including an nOAuth-style token from another tenant and an unverified Google email; a removed entry ends existing sessions.
    _Spec: spec.md#sign-in_
  - [x] **2.6** Per-administrator appearance (Administrator decision via [#2436](https://github.com/epiphany40223/parishkit/issues/2436)): `AllowlistEntry.appearance` (`device`, `light` or `dark`, default `device`) in its own migration. `base.html` renders `<html data-theme>` on the server for light or dark only, with no attribute for device or signed-out pages, so there is no browser storage and no flash on load. A CSRF-protected `POST /account/appearance/` answers 204 when saved (as the [UI spec's Appearance](../ui/spec.md#syncs-layer) says) and JSON refusals (400 unknown value, 403 signed out), never a redirect; each change is audited. The switch is the three-way radio group at the foot of the sidebar, saved in place by `sync.js`; like Sign out it keeps working while an update installs (`data-maintenance-exempt`, and the view is maintenance-exempt).
    _Spec: spec.md#sign-in_
  - [x] **2.7** Session lifetime (Administrator decision on #2212): `accounts/sessions.py` ends sessions after 60 minutes idle or 12 hours absolute, renewing activity at most once a minute. **For #2436's refresh helper:** automatic refreshes send `X-ParishKit-Read: passive` on GET or HEAD; they are served but never renew the session, and once it has ended they get `401` JSON `{"error": "signed_out"}` instead of a redirect. A POST is never passive.
    _Spec: spec.md#sign-in_
  - [x] **2.8** Sign-in page per the [UI spec](../ui/spec.md#sign-in): the centred card (`static/sync/components/signin.css`), one notice per outcome with the page title naming it (`accounts/outcomes.py`; signed out and session ended arrive through a one-shot session flag), the button's "Signing in…" working state, and browser and axe tests for every state.
    _Spec: ../ui/spec.md#sign-in_

- [x] **3** First-run setup, recovery and Settings (`pr/sync-core-setup`, Refs #2212; then `pr/sync-core-settings`, Closes #2212)
  - [x] **3.1** Setup token (`setup/tokens.py`): 256 bits from `secrets`, stored only as its SHA-256, compared with `hmac.compare_digest` even when no token is outstanding. Single use: the first browser to enter it claims it (a fresh random claim in its rotated session, stored hashed), and only that session reaches the wizard. A new token replaces the old one and its claim; finishing deletes it, but only while it still holds this session's claim. Wrong tokens are logged, not audited. The installer runs `parishkit-sync setup` (before setup only), which prints the address and the token; the token is never in the URL.
    _Spec: spec.md#first-run-setup_
  - [x] **3.2** Wizard (`setup/views.py`, templates `setup/templates/sync/setup_*.html`, `components/wizard.css` and `wizard.js`) per the [UI spec's wizard](../ui/spec.md#first-run-setup-wizard) and UI-R-040: the step bar and step list, "Continue to …" with the next step's name (or "Save and continue" once changed), Back and Leave setup that ask before discarding changes, field marks and an error summary (UI-R-015). Steps: sign-in provider (redirect address to copy, secret shown only as set or not set; an empty field keeps it only while the provider, tenant and client ID are unchanged), first administrator, save the master key (its file, ID, fingerprint and host command, never the key; the tickbox gates Continue; with no keys it explains and continues), time zone (a select; ParishSoft waits for #2219), then review and finish. The person types the "setup code"; a code that no longer works gets its own page. Each step saves on its primary and opens only after the earlier ones; saves are refused during maintenance. Sign-in stays closed until setup finishes: until then `setup/middleware.py` answers every page except the wizard and health with "setup isn't finished" (200, linking to the wizard; a passive refresh gets 409 JSON `{"error": "setup_unfinished"}`). Changing the provider kind, tenant or client ID resets every binding (Entra's `sub` differs per application); a new secret alone does not.
    _Spec: spec.md#first-run-setup, ../../ui-conventions/spec.md#wizards_
  - [x] **3.3** `parishkit-sync recover reset-binding ADDRESS | add ADDRESS | setup-token`. After setup, the token opens only the identity-provider step and Finish; before setup, the whole wizard. Every use, refused ones included, is audited and notified; the token is printed only, never audited or notified.
    _Spec: spec.md#host-side-recovery_
  - [x] **3.4** The core Settings page (`core/settings_page.py`, templates `core/templates/sync/settings*.html`, `components/settings.css` and `settings.js`) per the [Settings](spec.md#settings) page rules: sign-in provider (as in the wizard, with a warning that a new provider, client ID or tenant signs everyone out), administrators (a table; add; Remove and Unlink account behind confirm dialogs; the last Remove unavailable with its reason) and time zone (the wizard's zones). Each section is a region that saves in place through the helper (200 with the region and status words; 400 with marks, an error summary and the submitted values, never the secret; 409 when the form's section version is stale), and its Save is unavailable until something changes. The barrier refuses every save (503) and the page's controls wait with its reason. A GET of a section's address returns to the page. The wizard and the page share `accounts/changes.py` and `core/changes.py`. The other core settings show a "Not available in this version" notice until the issues that own them (#2437, #2219, #2468, #2226, #2215, #2214) add their sections and `CoreSettings` fields. Browser and axe tests: `tests/sync/browser/test_settings_browser.py`.
    _Spec: spec.md#settings_
    - [x] One page per section (#2517; Logs and Audit's layout is a separate change): `core/settings_sections/` is the registry, one module per section, each a `Section` (`base.py`) with its address, title, templates, form version, save and the setting `keys` it holds; `core/settings_page.py` serves any of them, and a new section adds its module and one entry in `__init__.py`. `later.py` is Coming later's list, each entry with the keys it promises and its issue; `tests/sync/test_settings_sections.py` fails, offline, while a registered section holds one, and the page goes away when the list is empty. `/settings/` and a GET of an earlier address redirect; the earlier save addresses still save.
      _Spec: ../ui/spec.md#settings_
  - [x] **3.5** Runtime handoff: the 512 MB footprint re-measurement is in `pr/sync-core-setup`'s human checklist.
    _Spec: ../spec.md#footprint_

## Sign-in decision branches

Checks run in this order; the first that fails decides. A refusal of a
verified token (rows from `issuer` on, which know the issuer) is audited as
`sign_in` / `refused` with its reason code, issuer and subject, nothing
else. Earlier refusals (rows 1-6) are logged with their reason code only:
anyone can send them to the unauthenticated callback, so auditing them
would let anyone grow the append-only audit trail. Every sign-in rotates
the session key (`test_signing_in_again_rotates_the_session_key`). Removing an entry or
resetting its binding ends its sessions
(`test_removing_the_entry_ends_its_sessions`,
`test_resetting_the_binding_ends_its_sessions`).

| # | Condition | Outcome | Test |
|---|---|---|---|
| 1 | Callback cancelled at the provider, error callback, missing, forged or replayed state, unconfigured provider ID, discovery or key fetch failure | `provider_error` | `tests/sync/test_signin.py`: `test_cancelled_at_the_provider`, `test_unknown_or_replayed_state`, `test_callback_for_an_unconfigured_provider`, `test_key_fetch_failure`, `test_discovery_failure_at_start`, `test_discovery_failure_at_callback` |
| 2 | No ID token in the token response, or an empty or oversized one | `token_missing` | `tests/sync/test_identity.py::test_token_missing`, `tests/sync/test_signin.py::test_token_problems_through_the_flow` |
| 3 | Header algorithm is not RS256 (HS256 key confusion, `none`) | `token_algorithm` | `tests/sync/test_identity.py`: `test_token_symmetric_algorithm`, `test_token_unsigned` |
| 4 | Key ID not in the provider's published keys | `token_key` | `tests/sync/test_identity.py::test_token_unknown_key` |
| 5 | Not a JWT, bad signature, expired, wrong audience, or missing `iss`/`sub`/`aud`/`exp`/`iat` | `token_invalid` | `tests/sync/test_identity.py`: `test_token_not_a_jwt`, `test_token_bad_signature`, `test_token_expired`, `test_token_for_another_client`, `test_token_missing_required_claim` |
| 6 | Audience list includes another client, or `azp` names another client | `audience` | `tests/sync/test_identity.py::test_token_shared_audience` |
| 7 | Subject empty, not a string, or over 255 characters | `subject` | `tests/sync/test_identity.py::test_subject_unusable` |
| 8 | Issuer is not the preset's: another Entra tenant (nOAuth), `common`, the v1 issuer, or Entra's issuer on a Google sign-in | `issuer` | `tests/sync/test_identity.py`: `test_entra_noauth_token_from_another_tenant`, `test_entra_multi_tenant_and_v1_issuers`, `test_google_rejects_other_issuers`; `tests/sync/test_signin.py::test_noauth_token_through_the_flow` |
| 9 | Entra `tid` missing or not the parish tenant | `tenant` | `tests/sync/test_identity.py::test_entra_tenant_mismatch` |
| 10 | Nonce missing or not this sign-in's (replayed token) | `nonce` | `tests/sync/test_identity.py`: `test_nonce_mismatch`, `test_no_expected_nonce`; `tests/sync/test_signin.py::test_wrong_nonce_through_the_flow` |
| 11 | Google `email_verified` not exactly `true` | `email_unverified` | `tests/sync/test_identity.py::test_google_email_unverified`, `tests/sync/test_signin.py::test_unverified_google_email_through_the_flow` |
| 12 | No usable address: Google `email`, or Entra `preferred_username` (the `email` claim is ignored) | `address_missing` | `tests/sync/test_identity.py`: `test_google_address_missing`, `test_entra_without_upn_is_refused_even_with_email`, `test_entra_ignores_the_email_claim` |
| 13 | Address not on the allowlist | `not_allowlisted` | `tests/sync/test_signin.py::test_not_allowlisted` |
| 14 | Entry bound to a different (issuer, subject), including a provider switch; also notified | `subject_mismatch` | `tests/sync/test_signin.py`: `test_subject_mismatch_is_refused_audited_and_notified`, `test_issuer_change_counts_as_a_mismatch` |
| 15 | Allowlisted, unbound | Admitted; (issuer, subject) bound | `tests/sync/test_signin.py::test_first_sign_in_binds_and_logs_in` |
| 16 | Allowlisted, bound to the same (issuer, subject); Google's two issuer forms count as one; addresses compare normalized | Admitted | `tests/sync/test_signin.py`: `test_bound_identity_signs_in_again`, `test_entra_sign_in_matches_the_upn`, `test_google_issuer_forms_bind_the_same_identity`, `test_mixed_case_entry_is_admitted` |
