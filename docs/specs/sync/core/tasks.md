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
| `src/parishkit/sync/core/` | Django app: health, page shell, Settings, setup |
| `src/parishkit/sync/accounts/` | Django app: allowlist, sign-in, recovery |
| `src/parishkit/sync/audit/` | Django app: the audit seam's minimal table |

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
Logs go to stdout and, later, to SQLite (see
[logging](../logging/spec.md#console-output)), so there is no log-file path.

## Seams for later issues

Each seam is one small, documented interface with a single call site, so
the later issue replaces the implementation without touching callers.

| Seam | Interface | Now | Owner |
|---|---|---|---|
| Audit | `parishkit.sync.audit.record(action, *, actor, target, outcome, details)` | Append-only `AuditRecord` table | [#2215](https://github.com/epiphany40223/parishkit/issues/2215) |
| Notify | `parishkit.sync.notify.send(level, subject, body)` | Logs at WARNING | [#2218](https://github.com/epiphany40223/parishkit/issues/2218) |
| Scheduler | `parishkit.sync.scheduler.start()`, called once from gunicorn's `post_worker_init` | No-op | [#2214](https://github.com/epiphany40223/parishkit/issues/2214) |
| Maintenance | `parishkit.sync.maintenance.active()` | Flag-file check | [#2226](https://github.com/epiphany40223/parishkit/issues/2226) (updater writes/removes the file) |
| Identity client secret | `parishkit.sync.secrets.put(name, value)` / `get(name)` | `PlaintextSecretStub` table in its own migration; only `parishkit.sync.secrets` may import it (a test enforces this); values never logged, rendered or audited | [#2213](https://github.com/epiphany40223/parishkit/issues/2213) must replace it and drop the table; never ships |
| Key escrow | `parishkit.sync.secrets.escrow_keys() -> list[(key_id, displayable)]` | Returns `[]`; the wizard's escrow step then says escrow is not available yet and does not block finishing | [#2213](https://github.com/epiphany40223/parishkit/issues/2213) must supply the keyring loader and make the step mandatory |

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

- [ ] **2** Sign-in: OIDC, allowlist, verified identity, subject binding (`pr/sync-core-signin`, Refs #2212)
  - [ ] **2.1** Create the `parishkit.sync.accounts` app with `AllowlistEntry` (normalized email, unique; bound issuer and subject, both empty until first sign-in; who added it and when) and `IdentityProvider` (kind `google` or `entra`, client ID, Entra tenant ID). No local passwords: an authentication backend that only restores sessions, never authenticates a password.
    _Spec: spec.md#sign-in_
  - [ ] **2.2** Create the `parishkit.sync.audit` app and `audit.record(...)` seam (append-only), and the `parishkit.sync.notify.send(...)` seam.
    _Spec: ../logging/spec.md#audit_
  - [ ] **2.3** Write the sign-in decision as one pure function over verified claims and the configured provider, returning an admitted entry or a refusal reason. Enumerate every refusal branch in this file before coding (see the table below).
    _Spec: spec.md#sign-in_
  - [ ] **2.4** Wire allauth's generic OpenID Connect provider with Google and Entra presets (discovery URL `https://accounts.google.com` or `https://login.microsoftonline.com/<tenant>/v2.0`), PKCE, a one-use nonce, signature verification even after a direct token exchange, and apps built in memory from `IdentityProvider` (never `SocialApp` rows). An adapter refuses signup and account linking; admission logs the user in directly and records the binding. Refusals are audited with issuer and subject only.
    _Spec: spec.md#sign-in_
  - [ ] **2.5** Tests with fake signed ID tokens (a test RSA key and JWKS) for every branch in the table, including an nOAuth-style token from another tenant and an unverified Google email; a removed entry ends existing sessions.
    _Spec: spec.md#sign-in_

- [ ] **3** First-run setup, recovery and Settings (`pr/sync-core-setup`, Closes #2212)
  - [ ] **3.1** Setup token: generated with `secrets`, stored as a SHA-256 hash, compared in constant time, single use, invalidated when setup finishes. Wizard access requires it.
    _Spec: spec.md#first-run-setup_
  - [ ] **3.2** Wizard back end and minimal views (stepper Next/Back, plain-language help): identity provider and OAuth client, first administrator, key escrow (through the escrow seam), timezone and core settings.
    _Spec: spec.md#first-run-setup, ../../stewardship/ui-conventions/spec.md#wizards_
  - [ ] **3.3** `parishkit-sync recover`: reset an entry's subject binding, add an entry, or issue a new setup token that reopens the identity-provider step. Every use is audited and notified.
    _Spec: spec.md#host-side-recovery_
  - [ ] **3.4** The core `Settings` model (single row) and a minimal Settings page; saves refused in maintenance mode and audited.
    _Spec: spec.md#settings_
  - [ ] **3.5** Runtime handoff: add the 512 MB footprint re-measurement to the PR's human checklist.
    _Spec: ../spec.md#footprint_

## Sign-in decision branches

Filled in by task 2.3; each row names the test that pins it.

| # | Condition | Outcome | Test |
|---|---|---|---|
