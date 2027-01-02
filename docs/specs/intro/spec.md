# ParishKit — Top-Level System Specification

This is the system-level specification for ParishKit. It captures the design
intent, goals, architecture, shared "common code" philosophy, configuration and
runtime model, testing/CI philosophy, and development guidelines for the whole
project. It is written so that a competent team could **re-create ParishKit from
these specs** without the existing source.

Per-tool behavior is specified separately, one document per command, under
`docs/specs/<tool-name>/`. This document is the shared foundation those tool specs
build on; they link back here rather than repeating shared material. The
ParishSoft REST surface ParishKit reads is analyzed in
[`docs/parishsoft-api-analysis.md`](../../parishsoft-api-analysis.md).

> Audience note: this spec is for people building/maintaining ParishKit. The
> repository `README.md` is the operator-facing guide (install, credentials,
> scheduling). Where this spec and the README overlap, the README is the
> authoritative operator documentation and this spec is the authoritative design
> intent; neither should duplicate the other's detail.

## Design intent and goals

ParishKit is a collection of command-line tools that a **parish IT
administrator** runs on a schedule to keep a parish's cloud services in sync
with ParishSoft. The non-negotiable design intents are:

1. **ParishSoft is the system of record.** Data flows *outward* from ParishSoft
   to other services (Google Workspace, Constant Contact, notifications).
   ParishKit reads ParishSoft and pushes derived changes outward. (Note: the
   ParishSoft API is no longer strictly read-only at the contact-field level;
   see [`parishsoft-api-analysis.md`](../../parishsoft-api-analysis.md). The
   command-line tools here only read from ParishSoft. The one write is the
   Stewardship portal's gated Member contact PUT, sent only by its census
   publication gateway; see [Coherent source layer](#coherent-source-layer).)

2. **Parish-neutral package code.** Nothing under `src/parishkit` may contain a
   parish's name, domain, ministry names, object IDs, credentials, or deployment
   paths. All parish-specific facts live in YAML config and credential files
   that the operator creates and that never enter the repository. This is what
   makes the kit reusable across parishes and safe to open-source.

3. **One tool, one job, one config file.** Each command does a single, auditable
   job, configured by exactly one YAML file passed with `--config`. Tools do not
   share mutable state with each other; they share *code*, not runtime data.

4. **Dry-run first.** Any tool that can change an external system refuses to
   write unless the operator explicitly chooses live mode. Example configs ship
   with `dry_run: true`. See [Dry-run and write safety](#dry-run-and-write-safety).

5. **Unattended operation with loud failure.** Tools are built to run from
   `cron` without supervision: they log structured output, can post Slack alerts
   on failure, and can email human-readable change summaries. Healthy runs stay
   quiet.

6. **Guardrails against surprising damage.** Sync tools abort rather than make
   large, unexpected deletions (for example, when a ParishSoft source
   unexpectedly comes back empty), with per-target tunable limits.

7. **Secrets stay on disk, loaded at runtime.** API keys, OAuth tokens, and
   service-account keys are files on the server with tight permissions,
   referenced by path from config and read at call time — never embedded in code
   or config values.

8. **Modest performance, high clarity.** The tools are not performance-critical.
   Prefer shorter, clearer, easily unit-tested code over clever optimization;
   avoid gratuitous inefficiency.

## Architecture and data flow

ParishKit is a single installable Python package (`parishkit`) that exposes
several console commands. Every command follows the same skeleton:

```text
parse argv (shared + tool-specific flags)
  → load + validate YAML config
  → resolve CommonOptions (CLI > config > built-in default)
  → set up logging (console text, optional JSONL file, optional Slack)
  → build the clients it needs (ParishSoft / Google / Constant Contact / email)
  → read source data (ParishSoft is the source of truth)
  → compute a desired end state
  → diff desired vs. actual in the target system
  → in dry-run: report the diff and stop; in live mode: apply the diff
  → optionally email a change summary; exit non-zero on operational failure
```

The **reconciliation pattern** (read source → read target → diff → apply or
report) is the heart of every sync tool. It is what makes dry-run meaningful: a
dry run executes everything up to "apply" and prints the diff.

Layering, innermost to outermost:

- **Foundation** (no external service deps): `config`, `logging`, `retry`,
  `files`, `auth`, `cli`.
- **Service clients**: `parishsoft` (+ `parishsoft_runtime`), `google.*`,
  `constant_contact`, `email.*`. Each wraps one external API, maps its failures
  onto ParishKit's error/retry model, and is independently unit-testable with
  mocks.
- **Tool modules**: `pk_<tool>.py`, one per command, holding that command's
  config schema, reconciliation logic, reporting, and `main()`.
- **Console entry points**: thin functions in `cli.py` that lazily import the
  tool module and delegate, declared in `pyproject.toml [project.scripts]`.
- **Wrapper scripts**: `scripts/<tool-name>/<tool-name>.py`, executable shims
  that exist so a tool can be run straight from a checkout; they only delegate to
  the package entry point.

## Repository layout

```text
src/parishkit/            Reusable, parish-neutral package code
  cli.py                  Entry points, error funnel; re-exports cli_options.py
  cli_options.py          CommonOptions, default paths (no provider imports)
  config.py               YAML loading + validation helpers
  logging.py              Console/JSONL/Slack logging, rotation, secret-safe files
  retry.py                RetryPolicy + retry_call/retry decorator
  files.py                atomic_write_text (owner-only, crash-safe)
  auth.py                 Credential-loading philosophy (docstring-only package)
  cli_arguments.py        Shared argument registration (no provider imports)
  paths.py                runtime_root(): late-bound PARISHKIT_ROOT default
  parishsoft.py           ParishSoft v2 client + data model loading/linking/filtering
  parishsoft_runtime.py   Build a ParishSoftClient from CommonOptions + YAML
  parishsoft_source.py    Coherent-source client (see "Coherent source layer")
  parishsoft_transport.py Bounded read transport + gated contact PUT session
  parishsoft_http_worker.py  Private helper process behind that transport
  parishsoft_pagination.py   Strict bounded pagination for coherent loads
  constant_contact.py     Constant Contact v3 client, OAuth device/refresh, contact mapping
  google/                 Google API helpers
    auth.py               Service-account/user creds, build_service, execute_google_request
    calendar.py           Calendar v3 list/patch helpers
    drive.py              Drive v3 metadata and XLSX-to-Sheets upload helper
    groups.py             Admin SDK Directory + Groups Settings helpers
  email/                  Email notification providers
    base.py               Email/Attachment models, build_message, provider_from_config
    google_workspace.py   Gmail SMTP via XOAUTH2 (service account + DWD)
    ms365.py              Placeholder provider (dry-run only)
  pk_cron_runner.py       Scheduler/runner tool
  pk_query_ps_memfam.py   Member/family lookup tool
  pk_print_ps_ministries.py  Ministry-name listing tool
  pk_validate_gcalendar_reservations.py  Calendar reservation auditor
  pk_create_ps_ministry_rosters.py       Ministry rosters → Drive/Sheets
  pk_sync_ps_to_ggroup.py Google Group membership sync
  pk_sync_ps_to_cc.py     Constant Contact list sync
  stewardship/            Stewardship campaign portal (Django); own specs
  statements/             Statements desktop app (Tkinter); own specs

scripts/<tool-name>/      One folder per command:
  <tool-name>.py          Executable wrapper (delegates to package entry point)
  example-config.yaml     Documented, fake-data config template
  README.md               Operator-facing per-tool docs
scripts/smoke-tests/      Human-run, credential-dependent checks (see testing section)
deploy/stewardship/       Compose files for the Stewardship portal

tests/                    pytest suite (mocked; no real credentials)
tools/stewardship-ops/    Host-side Stewardship operator scripts (release.sh,
                          release_evidence.py, pk-admin, ...)
install.py                Installs into a runtime tree
.github/workflows/        ci.yml (lint, format, docs, tests; main-tree evidence),
                          release-please.yml (release pull requests, tags),
                          release.yml (tag→evidence→build→image→release)
.github/release-please/   Each product's Release Please configuration
.release-please-manifest.json
                          The products' last released versions
pyproject.toml            Package metadata, entry points, deps/extras, ruff/pytest config
requirements.txt          `-e .[dev,google,slack,stewardship]` (dev/CI),
                          constrained by the pinned files under requirements/
CLAUDE.md (== AGENTS.md)  Contributor/agent instructions
docs/                     Documentation
  parishsoft-api-analysis.md  ParishSoft v1-vs-v2 API analysis
  specs/                  These specifications (intro, one per tool, and the
                          Stewardship set under specs/stewardship/)
```

Conventions enforced by this layout:

- Command behavior lives in `src/parishkit` modules exposed through console
  entry points; wrapper scripts only delegate. No ad-hoc `sys.path` edits.
- New wrapper scripts begin with `#!/usr/bin/env python3` and have the
  executable bit set.
- Specifications live under `docs/specs/` (this directory tree); broader
  documentation lives under `docs/`.

## Runtime model and installation

ParishKit installs into a single self-contained tree rooted at a configurable
location, resolved in this order: `--installdir` → `$PARISHKIT_ROOT` →
`/opt/parishkit`. `install.py` creates the tree, a private virtualenv, installs
the package (with chosen extras, default `google,slack`), and links stable
launcher symlinks under `bin/`.

Runtime directory tree and permissions (created by `install.py`):

| Path | Mode | Holds |
| --- | --- | --- |
| `<root>/` | `0750` | install root |
| `<root>/bin/` | `0755` | launcher symlinks to the venv console scripts |
| `<root>/config/` | `0750` | operator YAML config files |
| `<root>/credentials/` | `0700` | API keys, OAuth tokens, service-account keys |
| `<root>/cache/` | `0750` | cached ParishSoft responses |
| `<root>/logs/` | `0750` | JSONL log files |
| `<root>/reports/` | `0750` | generated reports |
| `<root>/run/` | `0750` | lock files and small run-state |

**Path-resolution contract** (implemented in `cli_options.py`):

- `$PARISHKIT_ROOT` (or `/opt/parishkit`) defines the *built-in default* for
  every runtime path: `config/`, `credentials/`, `cache/parishsoft/`, etc., plus
  derived defaults like `credentials/parishsoft-api-key.txt`.
- Every path is overridable by a CLI option **or** a YAML config value.
- A relative path read from a YAML config is resolved against the **config
  file's own directory** (so configs are portable); a relative path from the CLI
  is resolved against the current working directory.
- Precedence is always: explicit CLI value → config-file value → built-in
  default.

## Common code philosophy

ParishKit centralizes everything cross-cutting so individual tools stay small
and consistent. The rule: **option parsing, YAML loading, startup validation,
logging, Slack/email notification, retry, and authentication all belong in the
shared helpers, not in each tool.** A tool module should read mostly as
domain/reconciliation logic.

### Shared CLI layer

`parishkit.cli` provides the common command-line surface and the
`CommonOptions` dataclass that every tool resolves first. The dataclass, and how
it is resolved, live in `parishkit.cli_options`. `pk_cron_runner` imports that
module directly, so its `run_job` can be used without loading the other tools or
the providers.

- **Common flags** (added by `add_common_arguments`): `--config`; tri-state
  `--dry-run/--no-dry-run`, `--verbose/--no-verbose`, `--debug/--no-debug` (all
  default to `None` via `BooleanOptionalAction` so "unset" is distinguishable
  from explicit true/false); `--log-file`, `--log-dir`; `--slack-token-file`,
  `--slack-channel`, `--slack-log-level`; `--ps-api-key-file`, `--ps-cache-dir`,
  `--ps-cache-limit`. Tools call `parser_with_common_options(prog, description)`
  and then add only their own flags.
- **`resolve_common_options(args)`** merges CLI + the `common`, `logging`,
  `slack`, and `parishsoft` YAML sections into `CommonOptions`, applying the
  CLI > config > default precedence, validating the config values before CLI
  overrides are applied (so a bad YAML value still fails even when the same
  option is valid on the command line). It validates timezone / Slack level /
  cache limit and forces `verbose` on whenever `debug` is set. It rejects
  unknown keys in each section (see [Configuration system](#configuration-system)).
- **Tri-state `dry_run`** is special: it records both the resolved value and
  whether it was set explicitly (`dry_run_explicit`), used by the write gate.
- **`require_explicit_write_mode(options, tool_name)`** forces mutating tools to
  state intent: it raises `ConfigError` unless `dry_run` was set explicitly
  (CLI flag or config), so a write-capable tool never silently defaults to live
  writes. See [Dry-run and write safety](#dry-run-and-write-safety).
- **`run_user_facing(action)`** is the uniform error funnel: it runs the tool
  body and converts expected operational errors (`ConfigError`, `OSError`,
  `ParishSoftAPIError`, `GoogleAPIError`, `CCAPIError`, `RetryError`) into a
  single `ERROR: …` line on stderr plus exit code 2, while letting unexpected
  exceptions propagate as real tracebacks (genuine bugs stay visible).
- **Entry points** (`run_main`, `print_member_main`, …) lazily import their tool
  module and delegate to its `main()`. Lazy import keeps tools that don't need
  heavy optional deps (Google, Slack) cheap to start.

Defaults of note: `DEFAULT_PS_CACHE_LIMIT = "14m"`,
`DEFAULT_SLACK_LOG_LEVEL = "CRITICAL"`,
`DEFAULT_TIMEZONE = "America/Kentucky/Louisville"`. Cache-limit durations match
`^[1-9][0-9]*[smhd]$` (e.g. `30s`, `14m`, `12h`, `7d`).

### Configuration system

`parishkit.config` is intentionally tiny and strict:

- `load_yaml_config(path, required=…)` — loads a YAML file as a dict; empty file
  → `{}`; missing-but-required, non-mapping top level, and parse errors raise a
  user-facing `ConfigError` (YAML errors include line/column and a hint).
- Validation helpers: `require_mapping`, `require_keys`,
  **`reject_unknown_keys(section, allowed, name)`** (typo-proofing — every config
  section enumerates its allowed keys and rejects the rest), `validate_with`
  (normalizes `TypeError`/`ValueError` into `ConfigError`), and `resolve_path`
  (required path with config-relative semantics).
- **Philosophy: fail fast and specifically at startup.** Misconfiguration must
  produce a clear `ConfigError` before any external call — never a stack trace
  mid-run or a silently-ignored key. Each tool defines and validates its own
  config sections this way.

Config sections are namespaced. Shared sections (validated centrally): `common`
(`debug`, `verbose`, `dry_run`, `timezone`), `logging` (`log_file`, `log_dir`),
`slack` (`token_file`, `channel`, `level`, `notify_success`, `context`,
`include_output`), `parishsoft` (`api_key_file`, `cache_dir`, `cache_limit`,
`expected_organization`, `organization_id`). Tool-specific sections (`google`, `email`,
`constant_contact`, and per-tool sections) are validated by the owning module.

### Logging and notifications

`parishkit.logging` configures three sinks via `setup_logging(...)`:

- **Console** — human-readable text. Threshold layered by verbosity:
  `WARNING` default, `INFO` with `--verbose`, `DEBUG` with `--debug`.
- **File** — **JSON Lines** (one JSON object per line) via `JsonLogFormatter`,
  carrying timestamp/level/logger/message plus optional `exception`, `stack`,
  and a structured `extra` payload (`log_extra(value)` attaches arbitrary
  JSON-able context). Files use a `CompressingRotatingFileHandler` (size-based
  rotation, 50 MB × 50 backups by default, rotated files gzipped) and are
  created `0600` before logging opens them.
- **Slack** — `SlackLogHandler` posts records at/above a threshold (default
  `CRITICAL`) to a channel using a bot token read from a file. `slack_sdk` is
  imported lazily; Slack delivery failures are swallowed (logged once) so a
  notification problem never masks the original error. Supplying only one of
  token-file/channel is a `ConfigError`.

Handler swap is atomic: new handlers are fully built before old ones are removed
and closed, so a construction failure leaves the previously-configured logger
intact and never leaks file descriptors. Console/error/Slack text stays
human-readable; only the log *file* is JSONL.

Logger names use normal Python package names internally (`parishkit.*`) so
logger hierarchy, imports, monkeypatch targets, and tests remain conventional.
Output sinks display that package prefix as `pk.*` (`parishkit` becomes `pk`,
`parishkit.google.auth` becomes `pk.google.auth`) to keep operational log lines
short.

Email notifications are a separate concern handled by the
[email provider layer](#email-provider-layer); Slack is for alerting, email is
for human-readable change summaries.

### Retry policy

`parishkit.retry` is the single retry mechanism every service client uses.

- **`RetryPolicy`** (frozen dataclass): `attempts` (total tries), `initial_delay`,
  `backoff` (geometric multiplier), `max_delay` (cap), `jitter` (uniform random
  add-on to desynchronize concurrent callers). `delay_for_attempt(i)` computes
  the backoff.
- **`retry_call(func, policy=…, retry_on=…, sleep=…)`** retries `func` until it
  succeeds or attempts run out, then raises `RetryError` chained from the last
  exception. `sleep` is injectable so tests don't wait.
- **`TransientRetryError`** is the base class clients subclass to mark a failure
  retryable; `DEFAULT_RETRY_EXCEPTIONS` also covers timeouts/connection errors.
- **Idempotency rule:** only wrap small, repeatable operations. Writes that
  could duplicate on retry are made one-shot (`RetryPolicy(attempts=1)`) — e.g.
  Constant Contact POST creates and Google membership writes — while idempotent
  reads/updates use the normal multi-attempt policy. Each client maps its API's
  rate-limit/5xx responses to `TransientRetryError` and, on exhaustion,
  re-raises a single terminal error type (`ParishSoftAPIError`, `GoogleAPIError`,
  `CCAPIError`).

### Secrets and filesystem helpers

- `parishkit.files.atomic_write_text(path, text, mode=0o600)` writes via a
  same-directory temp file, `fsync`, then `os.replace`, so readers never see a
  partial file and secrets are never briefly world-readable. Used for token
  files and the ParishSoft cache.
- `parishkit.aead` is the encryption step for secrets a product stores in its
  own database: AES-256-GCM with a fresh random nonce, and the
  length-prefixed packing of what a value is bound to, which Stewardship's
  link and code digests and sealed boxes use too. The keyring, the
  stored form, limits and errors are the product's: Sync's
  [credential store](../sync/credential-store/spec.md) and Stewardship's
  [application encryption](../stewardship/architecture/spec.md#configuration-and-secrets).
  It needs the optional `cryptography` dependency, so the shared
  command-line tools and the host tools never import it.
- `parishkit.auth` is a documentation package: it codifies that credentials are
  located by path and read at runtime, never baked into code or committed.
- Secret files (API keys, tokens) are read with whitespace trimmed and kept out
  of logs. Credential files live under `credentials/` (`0700`).

### ParishSoft data layer

`parishkit.parishsoft` is the largest shared module and the read-side core. It
contains both the HTTP client and the parish data model.

- **`ParishSoftClient`** wraps a `requests.Session` preconfigured with the
  `x-api-key` header, applies the shared retry policy, and caches GET/POST
  responses on disk.
  - **On-disk cache**: responses are written (pretty, key-sorted JSON, atomic)
    under a per-tenant cache scope — a non-secret fingerprint of base URL + API
    key, plus the validated organization id — so one deployment can never read
    another tenant's cached data. `cache_limit` (e.g. `14m`) treats older files
    as misses.
  - **Pagination**: `get_paginated` / `post_paginated` ask for 500 rows a
    page, the size Stewardship uses, by page number from 1, with
    configurable parameter names, and handle both response shapes (a bare list,
    or an envelope `{data, pagingInfo}`) via `_extract_page`.
    - **End of a collection**: the page size is only a request, which
      ParishSoft may ignore or cap, so a short page never ends a read. An
      envelope's last page ends it once its total has been received; without
      a total, and for bare lists, pages are read until one is empty. A
      read that has not ended after 2,000 pages is an error.
    - **Changes during a read**: ParishSoft pages by position, so an edit,
      or a tie in its sort order, can move a row between pages and hide
      another ([#2910](https://github.com/epiphany40223/parishkit/issues/2910)).
      A read is not used when the total changes between pages, when the rows
      received do not match it, or when a record's own ID comes on a second
      page. The collection is then read again from its first page, up to
      three times, after 2, 5 and 10 seconds, and at most ten times in one
      run over all collections.
    - **Rosters** (WorkGroup and Ministry) may hold one person twice
      ([#4157](https://github.com/epiphany40223/parishkit/issues/4157)). A
      roster with a person on two pages is used once two reads in turn
      return the same rows, each as often, in any order: rows that tie in
      ParishSoft's sort may swap places at every read.
    - **Rows without an ID**: in every other collection, a row without its
      own ID fails the load at once, with an error that names the list, the
      field and the number of such rows. A roster's row that names nobody is
      kept and linked to nobody.
    - **Failure**: a collection that never passes fails the load with
      `ParishSoftAPIError`, which names the list, its total and the rows
      received, and nothing is cached: a tool given a partial list would
      remove the missing people from its groups.
    - **Not detected**, until the next run: in one read, a row removed from
      a page already read and another added, which leaves the total as it
      was and repeats nobody; a roster whose pages repeat and hide the same
      people in two reads in turn, in whatever order the rows come; and a
      row removed from the Member contact list, which gives no total (only
      preferred first names come from it).
  - **`validate_organization()`** confirms which organization the API key
    loads and, if `expected_organization` is configured, that its report name
    matches — guarding against pointing at the wrong tenant. Returns and
    caches the org id. A key that reaches exactly one organization loads it;
    one that reaches several
    ([#1554](https://github.com/epiphany40223/parishkit/issues/1554)) is
    refused unless `organization_id` (`--ps-organization-id`) or a unique
    `expected_organization` name selects one, and then the paginated reads
    drop the other organizations' records by their organization fields, as
    the Stewardship
    [organization scope](../stewardship/data/spec.md#parishsoft-organization-scope)
    describes.
  - `post_uncached` exists as a seam for ParishSoft POST calls that must not be
    cached (see
    [`parishsoft-api-analysis.md`](../../parishsoft-api-analysis.md)).
- **Data model**: `load_families_and_members(...)` is the central aggregation
  path. It validates the org, loads each entity type (families, members, family
  groups, family/member workgroups + their memberships, member contact info,
  ministry types + rosters, and optionally funds/pledges/contributions),
  cross-links them (members↔families, workgroups, ministries, giving), derives
  friendly display names and normalized email lists (an email field's
  addresses, separated by `;` only, are split by the shared
  `split_email_addresses`, which lowercases them and drops blanks and repeats;
  a value containing `,` stays one fragment, which Stewardship flags invalid
  and never sends to, #2260;
  the raw field is rewritten as those addresses joined by `"; "`), then
  filters per flags
  (`active_only`, `parishioners_only`, `include_deceased`,
  `load_contributions`). `rosters` (a `RosterChoice` of IDs) loads only
  those WorkGroup and Ministry rosters, each of which costs at least one
  request, and the lists of names of the kinds it uses
  ([#2729](https://github.com/epiphany40223/parishkit/issues/2729)). The data
  carries the choice, and a roster that was not loaded has no entry, while an
  empty one has an entry without rows, so that the two can be told apart. Code
  that takes each missing membership for one that has ended needs a full load;
  Stewardship refuses any other. `today` gives the day by which a Ministry
  membership is current, instead of the computer's own date. When a family is
  dropped, so is every roster row that names it. A row can name a member's
  former family, and that member's membership then goes too.
  `rows_follow_member` keeps it: a member's rows go only with the member. No
  command-line tool uses any of the three options, and nor does Stewardship.
  Derived fields are namespaced with a `"py "` prefix
  (e.g. `"py members"`, `"py ministries"`, `"py emailAddresses"`) to separate
  them from raw API fields.
- **Domain helpers** used across tools: email splitting/normalization,
  `member_is_active`/`member_is_deceased`, `get_family_heads`,
  `family_workgroup_emails` (layered precedence: workgroup members → heads → any
  member → family email), `ministry_membership_is_current`, and
  `salutation_for_members` (builds grammatical salutations for one or more
  members).

Which ParishSoft API ParishKit talks to, what it does and does not use, and the
read-only question are covered in
[`docs/parishsoft-api-analysis.md`](../../parishsoft-api-analysis.md).

`parishsoft_runtime.parishsoft_client_from_config(common, config)` is the bridge
from `CommonOptions` + YAML to a ready `ParishSoftClient`: it reads the API key
from `common.ps_api_key_file` at call time, applies cache dir/limit, and wires
`expected_organization` and `common.ps_organization_id`.

#### Coherent source layer

The Stewardship portal needs a ParishSoft load it can prove is complete, so it
does not use `ParishSoftClient`'s legacy behavior. Four opt-in modules, which
existing tools never touch, provide it:

- **`parishsoft_source`**: a client that reuses the shared loaders and the
  published v2 contracts, translates the loaders' pagination options to the
  endpoint's real wire fields, and disables every disk-cache operation.
- **`parishsoft_pagination`**: strict bounded pagination. A page that is
  malformed, shifted or over budget fails the whole load
  instead of returning a partial collection. The client first reads a
  shifted collection again, whole and from its first page, a bounded number
  of times, and keeps only a clean, complete read (see the Stewardship
  [full cycle](../stewardship/background-processing/spec.md#full-cycle)).
- **`parishsoft_transport`**: a finite read transport for callers that own a
  durable lease. Each session starts one persistent helper process and reuses
  its keep-alive connections; the parent enforces every request's hard deadline
  and kills the helper on timeout, lost ownership or failure.
- **`parishsoft_http_worker`**: that helper. The API key reaches it once on
  stdin (never argv, environment or a file); it admits only the allowlisted v2
  read endpoints, never follows redirects, and keeps provider text out of its
  diagnostics.

The transport also contains the single ParishSoft write: a Member contact PUT
that only `BoundedPublicationSession` can send. Only the Stewardship census
publication gateway (`stewardship.responses.publication_gateway`) builds that
session, so the PUT is gated. Every other helper
refuses a PUT. See the [Stewardship background-processing
spec](../stewardship/background-processing/spec.md) for how the portal uses this
layer.

### Google integration layer

`parishkit.google` wraps Google APIs behind one auth/retry seam. All optional
Google libraries are imported lazily so the base install doesn't need them;
absence raises a friendly `ConfigError` pointing at the `parishkit[google]`
extra.

- **`google.auth`**: `load_service_account_credentials(key_file, scopes, subject)`
  (the `subject` enables **domain-wide delegation** — the service account
  impersonates a real Workspace user); `load_user_credentials` /
  `run_user_oauth_flow` for installed-app OAuth bootstrap; `build_service` (with
  discovery cache off); and **`execute_google_request(request, policy, sleep)`**,
  which maps Google `HttpError`s onto the shared retry model (429/5xx →
  transient; else terminal `GoogleAPIError`).
- **`google.calendar`**: `list_events` (paginated, single-events expansion,
  start-time order) and `patch_attendee_response` (set this account's RSVP
  without disturbing other attendees). The patch sends attendee notifications,
  so ambiguous failures (transport errors, 5xx) are not retried; only a 429 or an
  explicit rate-limit 403, which Google rejects before applying, is retried with
  backoff (the `retryable_statuses`, `retryable_reasons` and
  `retry_ambiguous_failures` parameters of `execute_google_request`).
- **`google.drive`**: `get_file_metadata` and `update_file_with_xlsx`
  (shared-drive aware Drive metadata/file-replacement helpers).
- **`google.groups`**: `build_admin_directory_service` /
  `build_groups_settings_service`; `list_group_members`,
  `get_group_posting_permissions`, `insert_group_member`,
  `update_group_member_role`, `delete_group_member` (membership writes are
  one-shot).

The Google setup (Cloud project, service account, domain-wide delegation,
delegated user, per-tool scopes) is operator-facing and documented in the
repository README; tool specs reference the scopes they need.

### Constant Contact layer

`parishkit.constant_contact` is a self-contained Constant Contact **v3** client
plus its OAuth lifecycle and ParishSoft↔contact mapping.

- **`ConstantContactClient`**: authenticated GET (`get_all`, follows `_links.next`
  pagination, page size 500, refreshes and retries once after an unexpected 401),
  `put` (retryable), `post` (one-shot to avoid duplicate-create on a hidden
  success). Errors normalize to `CCAPIError`.
- **OAuth device flow**: `run_device_oauth_flow` (interactive, used by the
  documented smoke-test bootstrap), `refresh_access_token`, and
  `get_access_token` (loads the saved token, returns it if it has at least 60
  seconds of validity remaining, otherwise refreshes and writes it back — under
  an `fcntl` file lock so overlapping processes don't race; refresh is
  suppressed in dry-run so a dry run never rewrites credential files).
- **Mapping helpers**: `update_contact_body` / `sign_up_form_body` (copy only
  writable fields, strip periods from first names), `create_contact_dict`,
  `link_cc_data` and `link_contacts_to_ps_members` (resolve list/custom-field IDs
  to names and cross-link contacts with ParishSoft members by email).

### Email provider layer

`parishkit.email` sends human-readable notification emails behind a
provider-neutral interface.

- **`base`**: the `Email` and `Attachment` dataclasses, `build_message` (assembles
  a stdlib `EmailMessage`, multipart/alternative when HTML is present, bcc on the
  envelope only), the `EmailProvider` ABC with `send(message, dry_run=…)` (dry-run
  builds and returns the message unsent for inspection), and
  `provider_from_config` (selects the provider, rejects unknown keys, imports it
  lazily).
- **`google_workspace`**: sends via Gmail SMTP using **XOAUTH2** with the same
  service account + domain-wide delegation (scope `https://mail.google.com/`,
  delegated to a real mailbox) — no stored passwords. Refreshes the OAuth token
  only when needed. Its SMTP host defaults to `smtp.gmail.com`. Stewardship
  does not send through this provider: it sends everything through the
  Workspace SMTP relay
  ([Sending through the Workspace SMTP relay](../stewardship/background-processing/spec.md#sending-through-the-workspace-smtp-relay)).
- **`gmail_api`**: sends through the Gmail API with permission to send only
  (scope `https://www.googleapis.com/auth/gmail.send`), for ParishKit Sync
  ([its rules](../sync/providers/spec.md#mail)). `provider_from_config` doesn't
  offer it, so the command-line tools never use it, and neither does
  Stewardship.
- **`ms365`**: accepted as configuration today but a placeholder — real sending
  raises `ConfigError`; only dry-run works. (Illustrates the intended pattern for
  adding providers.)

## Dry-run and write safety

This is a cross-cutting safety contract, not a per-tool afterthought:

1. **Two-state intent for mutating tools.** A tool that can change an external
   system calls `require_explicit_write_mode`, which forces the operator to set
   `common.dry_run` explicitly (`true` for dry run, `false` for live) via config
   or `--dry-run/--no-dry-run`. There is no implicit live-write default. Example
   configs ship `dry_run: true`.
2. **Dry run reads everything, writes nothing.** A dry run performs the full
   reconciliation (read source + target, compute the diff) and reports exactly
   the additions/removals/role-changes it *would* make — but issues no target
   writes and sends no tool-specific email/report notifications. Shared logging,
   including configured Slack log handlers, still operates in dry-run so
   failures can alert operators. Token files are not refreshed/rewritten in
   dry-run.
3. **Destructive-change guardrails.** Sync tools cap how much they will delete in
   one run and abort instead of making surprisingly large removals (e.g. a source
   workgroup that unexpectedly came back empty), with per-target tunable limits.
4. **Tenant guard.** `expected_organization` is verified against the live
   ParishSoft organization name before any tool acts, so a misconfigured
   deployment cannot operate on the wrong parish.
5. **Idempotent, retry-safe writes.** Non-idempotent creates are one-shot; see
   [Retry policy](#retry-policy).

## Testing, CI, and quality philosophy

ParishKit separates **automated tests** (fast, mocked, credential-free, in CI)
from **smoke tests** (human-run, credential-dependent, never in CI).

- **Unit/automated tests** (`tests/`, `pytest`): cover all package logic with
  mocks/fakes for every external service. Injection seams exist precisely for
  this — `session=` on the clients, `sleep=` on retries, `flow_factory`/`build_fn`
  on Google, `smtp_factory` on email, `input_fn`/`print_fn`/`now`/`sleep_fn` on
  the OAuth flows. **Normal CI must never require real ParishSoft, Google,
  Constant Contact, Slack, or email credentials**, and must not hit the network.
  Tests also cover packaging/wrappers (`test_install.py`,
  `test_script_wrappers.py`, `test_cli_entrypoints.py`) and release tooling
  (`test_release_please.py`).
- **Smoke tests** (`scripts/smoke-tests/`): small, documented, human-run scripts
  that confirm a real credential set works *before* it is wired into a scheduled
  job. They read credentials at runtime, **prefer read-only calls, require
  `--send`/dry-run or explicit confirmation before any write, redact sensitive
  values, and stay out of normal CI.** They are operator tooling, not part of the
  test suite — and so are intentionally **not** given their own spec; this
  philosophy is their specification. They cover ParishSoft connectivity, Google
  API access, Constant Contact list access + the device-OAuth bootstrap, Google
  Workspace email, and Slack notification. Their operator instructions are in
  `scripts/smoke-tests/README.md`.
- **Lint/format**: `ruff` with rule sets `E,F,I,UP,B,SIM`, line length 88,
  double quotes, LF endings, target py312. Markdown is linted with
  `pymarkdown`; MD013 line length is disabled because this repo intentionally
  uses GitHub tables and one-line paragraphs in issue/PR-oriented prose.
- **CI** (`.github/workflows/ci.yml`) runs `ruff check`,
  `ruff format --check`, `pymarkdown --config .pymarkdown.json scan` and
  `pytest`, plus the Stewardship Compose, browser and PostgreSQL job groups. A
  draft PR gets fast feedback only. A non-draft PR, including one just marked
  ready (#2451), runs the jobs its changes can affect; a manual dispatch runs
  the full suite by default. A push to `main` does not retest: its
  `main-tree-evidence` job reports, for each product, whether a successful
  full run already covers `main`'s tree (normally the release train's), and
  never dispatches one; a nightly workflow dispatches one full run on
  `main`'s head of the products none covers (#2787; see
  [Nightly evidence](../../guides/stewardship-test-efficiency.md#nightly-evidence)).
  The CI jobs are required status checks on `main`; protected auto-merge
  replaces the merge queue. PRs also enforce **DCO sign-off** through the
  repository DCO app. See
  the [execution policy](../../guides/stewardship-test-efficiency.md#execution-policy)
  for review gates, test reuse and the merged-result validation tradeoff.
- **Local validation must match CI** exactly:
  `python -m ruff check .` · `python -m ruff format --check .` ·
  `python -m pymarkdown --config .pymarkdown.json scan $(git ls-files '*.md')` ·
  `python -m pytest`.
- **Coverage intent**: every behavior with a branch — config validation,
  precedence resolution, error/retry mapping, reconciliation diffs, guardrail
  limits, salutation/email edge cases — has a focused test. Prefer code shaped
  to be testable (small pure functions, explicit steps) over code that needs
  elaborate mocking.

### Updating GitHub Actions

Every action a workflow uses is pinned to a full commit, with its release in
a comment (`uses: OWNER/NAME@COMMIT # vX.Y.Z`;
`tests/test_release_please.py` refuses any other form, #3438). A pin never
moves by itself, so Dependabot (`.github/dependabot.yml`, #3475) looks for
newer releases of the actions, and of nothing else, on the first of each
month, and opens at most one pull request, headed `ci(deps): ...`, that
moves every pin that is behind together with its comment. Its type is `ci`
because it changes only workflows; `build(deps)` is for what a product
ships. Neither makes a release.

That pull request is never merged. A commit carries a person's sign-off
under the Contributor's Declaration, and Release Please's are the one
recorded exception ([Commit messages](#commit-messages)). Each month the
coordinator:

1. If its runs are still going, cancels every run on Dependabot's branch
   (up to four: `ci.yml`, and `statements.yml`, `security-scan.yml` or
   `archive-libreoffice.yml` when its own file changed); step 3's runs
   repeat them.
2. Takes its change into a branch of their own: on a new branch from
   `main`, `git fetch origin pull/N/head` (N is its number),
   `git cherry-pick --no-commit FETCH_HEAD`, a check that `git diff --cached`
   changes only `uses:` lines under `.github/workflows`, and `git commit -s`,
   with a header such as
   `ci(deps): move GitHub Actions to their newest releases` and a body that
   lists each action's old and new release. Read each release's notes
   first. For a release that breaks something here, change the workflow in
   the same pull request, or keep that action's old pin (restore its lines
   before committing) and file an issue.
3. Opens a pull request with that header as its title, so nobody retitles
   anything, and closes Dependabot's with a link to it. `.github/` is in no
   product's package ([What Release Please reads](#what-release-please-reads)),
   so the change is in no release.

A change to a workflow runs the whole CI. Release Please and its App token
run in `release-please.yml` on the merge's own push to `main` and every
hour, so the coordinator watches the Release Please run the merge starts
and the next hourly build, and does not merge during or just before
04:00-07:00 UTC, the nightly release's hours. Only attestations, cosign and
the SBOM wait for the next tagged release, which a person watches.

## Versioning and releases

- **Three products release, each on its own.** Stewardship, Sync and
  Statements
  ([#3413](https://github.com/epiphany40223/parishkit/issues/3413)) have
  their own semantic versions, in `src/parishkit/PRODUCT/version.py`, their
  own changelogs, in [`docs/changelog/`](../../changelog/stewardship.md), and
  their own GitHub Releases. `pyproject.toml`'s version is the Python
  distribution's: the `pk-*` command-line tools print it, no release follows
  it, and it is raised by hand when the package changes for whoever installs
  it. No release attaches that distribution: Stewardship and Sync each ship a
  container image, and Statements ships desktop apps for Windows and macOS.
- **Tags** are `stewardship-vVERSION`, `sync-vVERSION` and
  `statements-vVERSION`, on commits of `main`. Stewardship releases up to
  `v1.23.0` were tagged `vVERSION`; every
  tool that looks for earlier releases counts both forms for good (the
  release-order check in `release_evidence.py` ranks them by version; the
  upgrade-parity test takes the nearest under either), and a version is never
  tagged under both. `tools/release_tags.py` holds the prefixes. The image
  tag stays the bare version (`stewardship:1.24.0`). Tags up to
  `stewardship-v1.48.0` are annotated and Release Please's are lightweight,
  so no tool reads a tag's type. What makes a tag a release is that `main`
  holds its commit and that the commit's version file and manifest name it.
- **Only the release App makes, moves or deletes a release tag.** The
  repository's tag ruleset "Release tags" keeps creating, updating and
  deleting `stewardship-v*`, `sync-v*` and `statements-v*` for the GitHub
  App that Release Please signs in as, its only exception: administrators
  are refused too. If a tag must go after all, see
  [below](#when-a-release-tag-must-go-after-all).
- **Release Please prepares each release**
  ([#3241](https://github.com/epiphany40223/parishkit/issues/3241)).
  `release-please.yml` keeps one pull request open per product with something
  to release, titled `chore(release): release PRODUCT VERSION`. It sets the
  version from the [commit types](#commit-messages) (a breaking change gives a
  major version, `feat` a minor, anything else a patch), and adds the
  changelog entry. It changes nothing but the version file, the changelog and
  `.release-please-manifest.json` (the last released versions). A product
  with no `feat`, `fix`, `perf` or `revert` since its last release has no
  pull request. Never change those files any other way, with one exception: if
  a release tag is ever higher than the manifest's version, the rebuild fails
  rather than release a version twice, and says what to set. It is rebuilt on
  `main`'s head every hour for Stewardship and every day for Sync, when `main`
  has moved, and on demand with
  `gh workflow run release-please.yml -f product=PRODUCT`
  ([why not on every push](#what-release-please-reads)); Statements', which
  releases rarely, only on demand.
- **Merging that pull request is the release**, and the only way to make one:
  nobody creates or pushes a release tag. For Stewardship it is also the only
  step: everything after it runs by itself, and a person is needed again only
  when something fails. So never merge one unless a human has authorized that
  release (Administrator, 2026-12-15, #3241). The coordinator may merge
  Stewardship's nightly under the standing nightly release authorization;
  Sync's needs the Administrator's word each time.
- **What then happens.** `release-please.yml` tags the merge commit and drafts
  the GitHub Release with the changelog entry. The tag starts the product's
  release workflow, [`release.yml`](../../guides/stewardship-release-image.md)
  for Stewardship and
  [`sync-release.yml`](../sync/deployment/spec.md#release-and-image) for Sync.
  Each requires a successful full CI run that covers the tagged tree
  ([release evidence](../../guides/stewardship-test-efficiency.md#release-evidence)),
  builds its image, signs it and attests its provenance and SBOM, adds its
  release record ([release assets](../host-tooling/spec.md#release-assets);
  Stewardship's since #3216), completes the draft, and publishes it as its
  last act. Nobody is offered a draft, so nobody is offered an untested
  release. A published release is never changed
  ([HT-R-007](../host-tooling/spec.md#release-assets)). The workflow must
  start from the tag, because an image's provenance names the workflow at that
  tag; so Release Please uses a GitHub App's token, since GitHub starts no
  workflow for what the default token creates. The App's client ID, shown on
  its General settings page, is the repository variable
  `RELEASE_PLEASE_CLIENT_ID`
  ([#3481](https://github.com/epiphany40223/parishkit/issues/3481)), and its
  private key the secret `RELEASE_PLEASE_APP_PRIVATE_KEY`.
- **Stewardship merges first, then tests.** The tag fixes the commit, so
  `main` never holds still for a release
  ([#2659](https://github.com/epiphany40223/parishkit/issues/2659)).
  `release.yml` first refuses a tag that no merged release pull request made,
  and a release that needs an earlier one first. It then starts the full CI
  run on the tag itself, unless one that covers the tagged tree exists (the
  nightly run, or a release train's), and publishes only once it has passed.
  The cost is a version number when it fails. The one exception is a major
  version, or a release with manual prerequisites, whose failure would cost
  more: **test it first**, with a full run on `main`'s head that passes while
  `main` is held still, before the merge.
- **A change merged just before the release** may reach `main` after the pull
  request was last rebuilt. The release has it, and its changelog does not, so
  `release.yml` lists it in the release notes. A breaking one is refused, since
  the version would not show it.
- **Sync's release needs two more steps**, because each is approved by hand: a
  full CI run before the merge, and a reviewer's approval of its protected
  environment before it publishes
  ([Sync release guide](../../guides/sync-release.md)).
- **Statements' release needs no CI evidence.** For its paths, and for
  its release pull request, `ci.yml` runs only `validate`'s lint and the
  shared tests that read its files, none of Stewardship's or Sync's
  checks: its own workflow,
  `statements.yml`
  ([#3414](https://github.com/epiphany40223/parishkit/issues/3414)), tests
  and builds it, and on its tag tests, builds and publishes the apps. Its
  release is never the repository's latest. Its merge needs the
  Administrator's word each time. The products share
  `.release-please-manifest.json`, whose lines are adjacent, so another
  product's release puts an open Statements release pull request into
  conflict: dispatch its rebuild after one.
- **`tools/stewardship-ops/release.sh`** is a convenience for whoever merges
  Stewardship's pull request from a terminal. It checks first what would spend
  a version number (a stale pull request, a required check that has not
  passed, a covering CI run that failed, an earlier release that is needed),
  merges, waits for the release, verifies the image's provenance and prints
  its digest. See the
  [operator scripts guide](../../guides/stewardship-operator-scripts.md#releases).
- **A published release stands**, even when its run failed: GitHub may report
  an error after it has published, and someone may re-run a finished release
  (`release.yml` then stops before it builds or pushes anything). Never delete
  it or its tag, and never use its version again; put right whatever is wrong
  with it in the next version. So before deleting anything below, ask
  `gh release view TAG --json isDraft`: `false` means published. If that
  cannot be answered, delete nothing.
- **A release that fails after its tag** normally stays a draft that nobody is
  offered, and its run's summary says whether it did and what to do. When the
  cause was not the code, re-run what failed. Otherwise its version number is
  spent; leave its draft and its tag where they are, and fix forward
  ([#3339](https://github.com/epiphany40223/parishkit/issues/3339)):
  1. From now on never re-run the failed release or publish its draft: either
     would offer it as the latest release, even after its successor. Say so in
     the draft's title, where the Publish button is:
     `gh release edit TAG --title "TAG (failed: never publish)"`.
  2. For Stewardship, start the pull request that fixes `main` with a commit
     such as
     `fix(stewardship): also ship 1.51.0 (docs/changelog/stewardship.md)`,
     which adds the failed release's tag to `UNPUBLISHED_TAGS` in
     `tools/release_tags.py`. Until it is there, the upgrade-parity test
     starts from the failed release and cannot see what that one broke. With
     it, that test and the release-order check compare with the last published
     release, the one sites run. For Sync, which has neither check, let the
     title or a commit of that pull request say the same.
  3. Then fix the cause. Never edit a migration of the failed release, only
     add one that mends it (the
     [post-launch schema policy](../stewardship/operations/spec.md#post-launch-schema-policy)
     has one exception), and leave `bootstrap-sha` alone (it counts only when
     the tag is gone).
  4. Release the next version, and never use the failed number again: an
     image or a log may carry it. Release Please counts on from the failed
     release, which has three consequences:
     - The next changelog entry lacks the failed release's changes. They stay
       listed in the product's changelog file under the failed version, and
       in its draft; the commit of step 2 is the line that points there.
     - The fix must have a type that makes a release (`fix`, say) and touch
       the product's files, or no release pull request opens. For
       Stewardship, that commit sees to this too.
     - The version no longer shows a breaking change of the failed release
       (after 2.0.0 comes 2.0.1). Carry over its manual prerequisites, and
       test the next one first (for Stewardship, `release.sh --test-first`,
       which insists on it only for a major version).
- **Two rare leftovers of a run that stopped halfway.** If a release's tag
  already exists when its pull request merges, which the ruleset now prevents,
  Release Please makes the draft but GitHub starts no workflow. If the tag has
  no published release, its number is spent: leave both, and recover as
  above. If it has one, that version was used already: keep the tag and the
  published release, and delete only the new draft. If Release Please fails
  after making the draft but before it labels the pull request
  `autorelease: tagged`, its next run makes a second draft for the tag: delete
  one of them before the release run publishes, or the unpublished one
  afterwards. Wherever one tag has two, delete the draft on the repository's
  Releases page: `gh release delete TAG` takes the published one.
- **A spent tag whose draft was deleted** needs nothing more than the steps
  above: Release Please finds the tag either way.

### When a release tag must go after all

Leaving a spent tag costs little, so this is only for a tag that does harm,
and never for a published release. An administrator:

1. Checks that `gh release view TAG --json isDraft` says `true`, or that the
   tag has no release at all.
2. Sets the ruleset "Release tags" to Disabled (Settings, Rules, Rulesets).
3. Runs `gh release delete TAG --cleanup-tag --yes`, or
   `git push origin :refs/tags/TAG` when there is no draft. With the ruleset
   active, the first would delete the draft and then be refused the tag.
4. Sets the ruleset back to Active at once.
5. Has a pull request take the tag out of `UNPUBLISHED_TAGS`, if it is there:
   the upgrade-parity test refuses an entry without a tag.
6. If the manifest still names that version, has a pull request set
   `bootstrap-sha` in the product's `.github/release-please/` file to the
   commit of its last published release. Without the tag, Release Please
   starts from there, so the next changelog entry also lists the failed
   release's changes. The number stays spent.

### What Release Please reads

Each product has its own configuration in `.github/release-please/`.
Stewardship's package is the whole repository except Sync's own directories,
Statements' package, `docs/`, `tests/` and `.github/`; Sync's is
`src/parishkit/` except Stewardship's and Statements' packages; Statements'
is `src/parishkit/statements/` alone, since it uses no shared code. So
shared code counts for Stewardship and Sync. Files decide this, never a
commit's scope, which has three consequences:

- **Sync's image and locks are outside its package**, and so are Statements'
  lock and workflow. A change only to `deploy/sync/` counts for no product,
  and one to `requirements/sync.txt`, `requirements/sync-build.*` or
  `requirements/statements.txt` counts for Stewardship. To release a fix made
  there, such as a security fix in Sync's image, have the pull request change
  a file under `src/parishkit/sync/` (or `src/parishkit/statements/`) as
  well.
- **A breaking change must touch one product's files only.** Beside shared
  code it would give the other product a major version too. Put the shared
  part in a pull request of its own.
- A product's changelog also lists shared changes made for the other.

Release Please reads `main`'s whole history, merge commits and the commits
they brought in alike, newest first by date, and stops at the product's last
release. This repository merges pull requests with merge commits. So it always
sees the merge commit, whose body is the pull request's title. It also sees
each of the pull request's own commits that is dated after the release, which
is most of them; one dated before the release and merged after it lies beyond
the release, and is never seen. Therefore:

- **A pull request's title is a commit header**, `type(scope): description`,
  whose type is as strong as its strongest commit's: a breaking change over
  `feat`, over `fix`, `perf` and `revert`, over everything else. It can be the
  only line about the pull request in the changelog, and the only thing that
  sets the version.
- **A pull request that lands several changes** (an integration branch) still
  has such a title. To list each change in the changelog, give the merge
  commit a body of commit headers, one to a paragraph:
  `gh pr merge N --merge --body-file FILE`, with a `BREAKING CHANGE:` footer,
  never `!`, for a breaking one.
- **A breaking pull request** needs a commit override block in its
  description, because Release Please cannot read `!` from a merge commit.
  CI can check the block, which it cannot check a merge commit's body:

  ```text
  BEGIN_COMMIT_OVERRIDE
  feat(stewardship)!: need PostgreSQL 19

  fix(stewardship): refuse an older server by name
  END_COMMIT_OVERRIDE
  ```

  Such a block replaces the title **and every commit** of the pull request.
  Its entries are listed once, like any other, but its breaking change's note
  repeats for each commit newer than the last release.
  Otherwise use it only to correct the changelog after a merge, until the
  release: edit the description, then rebuild the release pull request. On a
  stacked pull request, first check with
  `gh api repos/OWNER/NAME/commits/MERGE_COMMIT/pulls` that GitHub associates
  the merge commit with it; for about one merge in thirty it names another,
  whose title the block would then replace.
- **Never write either marker's name in a description's prose.** Release
  Please takes whatever follows the first mention as the block.
- **A changelog lists each change once**
  ([#3444](https://github.com/epiphany40223/parishkit/issues/3444)). Release
  Please would list most twice, by the merge commit and by the commit itself,
  and has no setting that leaves out either one. So while it rebuilds a
  release pull request, `tools/ci/changelog-once.cjs` drops an entry when the
  merge commit that brought its commit in has an entry with the same words
  under the same heading, and moves the issues it refers to there. It does so
  in what Release Please is about to send, so the changelog, the pull
  request's description and the release notes taken from it agree, and the
  branch is still pushed once. The version is not touched: Release Please
  sets it first, from every commit.
  - A commit that says something its pull request's title does not stays
    beside the title's entry: the staff are told what changed from this list.
  - If it cannot be done, the changelog keeps its repeats, the rebuild
    succeeds with a warning, and the release can go on.
  - `release_please.py` kills a git call after one minute, and the script
    kills `release_please.py` after two. Recorded exceptions to the
    [process-safety rules](../process-safety/spec.md#limits-stopping-and-reaping):
    KILL comes at once and goes to that process alone (PS-R-004, PS-R-013),
    since it only reads the checkout and leaves nothing to clean up; and the
    record is the workflow run's log, which outlives the job (PS-R-014).
  - Never avoid repeats with an empty merge commit body. The repository's
    default merge message must stay the pull request's title
    (`merge_commit_message`: `PR_TITLE`): without it, Stewardship `1.50.0`
    would have lost three of the six pull requests it lists, whose commits
    were older than `1.49.0`.
  - Versions released before this keep their repeats, as their published
    notes do.

`ci.yml`'s `commits` job holds every pull request to these rules
(`tools/ci/release_please.py title`), and
[`tools/ci/pr-ready`](../../guides/stewardship-test-efficiency.md#checking-a-pull-request)
asks again before a merge, since editing a title or a description starts no CI
run. Dependabot's pull requests are never merged, so nobody retitles them
([Updating GitHub Actions](#updating-github-actions)).

**Why the pull requests are not rebuilt on every push.** Release Please reads
back to the product's last release, and needs a GitHub REST call for every
commit but a lone pull request's merge: 453 for `main`'s last 500 commits on
2026-12-15. `main` gains 100 to 125 commits a day and up to 16 merges an hour,
and the App may make 5,000 calls an hour. So a push only tags merged release
pull requests, which takes a few calls, and the rebuilds run on a schedule
(hourly for Stewardship, daily at 05:47 UTC for Sync, skipped while the pull
request is already on `main`'s head, so its checks are not restarted) and on
demand; Statements' only on demand. Each product's `commit-search-depth` bounds
how far one reads: 1,000 commits for Stewardship (8 to 10 days without a
release), 4,000 for Sync (a month or more) and 500 for Statements (about 4
days). An hour holds Stewardship's rebuild and at most one other, Sync's or a
dispatched one, at most about 4,500 calls (`tests/test_release_please.py` keeps
the depths so, with a margin of about 470 calls, about half of one Stewardship
rebuild, which is not to be spent). So never dispatch Statements' rebuild
between 04:00 and 07:00 UTC, the hours of Sync's rebuild and Stewardship's
nightly release. A rebuild that hits the App's limit anyway fails, with
GitHub's rate-limit error, while it is still reading (Release Please reads
every commit before it writes anything), and is dispatched again.

Release Please reads `main` newest first, in `git log`'s order, and stops at
the product's last release. Beyond its depth it silently drops the older
commits, but it keeps only those that change the product's files anyway
([#3413](https://github.com/epiphany40223/parishkit/issues/3413)), and a
branch's own commits only add to its merge commit, which carries the same
change. So the rebuild first looks, among the commits it reads, for one of
`main`'s own (a first parent) beyond the depth that changes the product's
files and would change its version or changelog (a breaking change, or a
`feat`, `fix`, `perf` or `revert` header, in its message or, for a merge, in
any paragraph of its body), and fails instead, naming it and the depth that
would reach it. Then release the product, or raise its
depth for one release in a pull request of its own: one rebuild may read
about 5,500 commits, if no other runs within the hour. Statements, which
releases rarely, can lag far behind `main` without harm, but each change to
it must be released within about 500 commits of `main`, about 4 days
(Administrator, 2026-12-18): release it soon after its changes merge.

To choose a version by hand, merge a commit with a `Release-As: X.Y.Z` footer
that changes a file in that product's own directory, `src/parishkit/PRODUCT/`
(one that changes no file, or only excluded ones, is ignored; one in shared
code sets both versions), written after the product's last release.

## Development guidelines

- **`main` is production**; no release branches. Do work on a topic branch named
  `pr/<short-topic>` and land it via a GitHub pull request. Never commit directly
  to `main`. Git worktrees are fine (avoid repo-global commands like `git stash`
  / `git worktree prune` inside a worktree).
- **Sign off every commit** (`git commit -s`, real name + email) per the
  Contributor's Declaration; this applies to AI-assisted work too. CI enforces
  DCO on PRs.
- **No AI attribution** in commits — no `Co-Authored-By:` for AI tools, no
  "Generated with" trailers.
- **Commit messages** follow Conventional Commits, as
  [Commit messages](#commit-messages) below describes; use a message file for
  multi-line messages.
- **One logical change per commit**; keep drive-by fixes as separate commits;
  squash fixups before merge.
- **Specs live in `docs/specs/`** (this tree), broader docs under `docs/`.
  Architecture/behavior documentation belongs here, cross-linked, with no
  duplicated prose — link instead of copying so multiple copies never drift.
- **Code style/comments**: target Python 3.12+; prefer shorter, clearer code that
  is easy to unit-test; functions of three or more lines get at least a short
  docstring; longer/subtler code gets inline comments explaining *why*. Match the
  surrounding code's idiom.
- **Parish-neutral always**: never commit credentials, secrets, local logs,
  caches, generated reports, local runtime config, parish names, domains, or
  object IDs. Generated/third-party artifacts (e.g. fetched OpenAPI specs) are not
  committed either.
- **Reuse shared helpers**: option parsing, YAML loading, validation, logging,
  notification, retry, and auth go through `parishkit.cli/config/logging/retry`
  and the auth helpers by default.
- **API modernization** is allowed during migration when current supported APIs
  or client patterns are better, but preserve behavior unless an intentional
  change is documented, and keep compatibility risks visible.

### Commit messages

Every commit message follows
[Conventional Commits 1.0.0](https://www.conventionalcommits.org/en/v1.0.0/)
(#3241):

```text
fix(stewardship): keep the reminder date when a send is retried

The body explains why the change was made, wrapped at 75 columns.

Refs #1234

Signed-off-by: Real Name <real.name@example.org>
```

- **Header**: `type(scope): description`, at most 72 characters. Types:
  `feat`, `fix`, `docs`, `test`, `ci`, `build`, `refactor`, `perf`, `style`,
  `chore`, `revert`. The scope is optional; one that is given is a single
  listed area, never empty (`fix():` fails) and never two (`fix(sync,ui):`
  fails). Scopes: `stewardship`, `sync`, `statements`, `ui`, `parishsoft`,
  `cli`, `help`, `deps`, `security`, `release`. The description is
  imperative, starts in lower case even when its first word is a name, and
  has no trailing period:
  reword so the name comes later (`fix(parishsoft): retry ParishSoft reads`,
  not `fix(parishsoft): ParishSoft reads retry`). The old area prefixes
  become scopes or types: `stewardship:` becomes `feat(stewardship):`,
  `fix(stewardship):` and so on, `tests:` becomes `test:`, and
  `requirements:` becomes `build(deps):`.
- **Which type**: `feat` for something new that an installed site's users or
  operators can see or use, and `fix` for a bug they can see that the
  commit fixes. A change they cannot see takes one of the other types
  (`refactor`, `perf`, `test`, `ci`, `build`, `docs`, `style` or `chore`),
  however large. Release notes and versions follow these types (see
  [Versioning and releases](#versioning-and-releases)).
- **Breaking changes** take `!` after the type or scope
  (`feat(stewardship)!: require PostgreSQL 17`), or a `BREAKING CHANGE:`
  footer, and mean a major version. A change is breaking only when a
  release's upgrade needs manual prerequisites or it drops a supported
  platform. An internal code or API change is never breaking, however much
  it renames or removes (Administrator, 2026-12-15).
- **Body**: after a blank line, say why. No line after the header is longer
  than 75 characters, except one holding a URL or a trailer ending in an
  address. git's comment lines (`#` alone or followed by a space or tab) and
  everything below its scissors line are not checked; only a commit-msg
  hook sees them, since git strips them from the stored message.
- **Trailers**: the last paragraph holds a `Signed-off-by:` trailer (the
  sign-off above, which `git commit -s` adds) and never AI attribution: no
  credit trailer (`Co-authored-by:`, `Assisted-by:`, ...) that names an AI
  tool (such as Claude Code, GitHub Copilot, ChatGPT, Codex, Gemini, Cursor,
  Windsurf, Amazon Q, Grok or Devin AI) or carries an AI tool's or bot's
  address, and no "Generated with" line or `Generated-with:` trailer. A human
  co-author passes, whatever their name.
- **Merge commits**, known by their two parents, are skipped. Every other
  commit is checked whatever its header says, so git's own `Revert "..."`,
  `Reapply "..."`, `fixup!`, `squash!` and `amend!` messages fail. Reword a
  revert as `revert: <the reverted commit's header>` with
  `This reverts commit <sha>.` in the body, and squash fixups
  (`git rebase -i --autosquash`) before pushing for review.

CI's `commits` job checks every commit a pull request adds, drafts
included, with [commitlint](https://commitlint.js.org/) and
`@commitlint/config-conventional`, pinned with a lock file in
`tools/ci/commitlint/` like the browser test packages. That directory holds
the configuration (`commitlint.config.mjs`), the types, scopes and limits
(`conventions.json`, which `tests/test_commitlint.py` holds equal to the
lists and limits here), and the sample messages the job tests the rules
with first (`commitlint.test.mjs`). A change under that directory runs
only the `commits` job and `validate` (which runs `tests/test_commitlint.py`),
none of either product's heavy jobs. The job's failure blocks merging:
`tools/ci/pr-ready` requires it to pass
([Checking a pull request](../../guides/stewardship-test-efficiency.md#checking-a-pull-request)),
and so does the branch ruleset once `commits` is added to its required
checks ([Protected gates](../../guides/stewardship-test-efficiency.md#protected-gates)).
To check a branch before pushing, as the job does:

```sh
npm ci --ignore-scripts --prefix tools/ci/commitlint
for sha in $(git rev-list --no-merges --reverse origin/main..HEAD); do
  git log -1 --format=%B "$sha" |
    tools/ci/commitlint/node_modules/.bin/commitlint       --config tools/ci/commitlint/commitlint.config.mjs || echo "fails: $sha"
done
```

Pull requests opened before the check's cut-over (2026-12-16T00:00:00Z,
`GRANDFATHER_OPENED_BEFORE` in the job, which the coordinator sets to the
check's merge time just before merging it) may keep their old-style
commits: either reword them when the branch is next rebased, or add the
`commits: grandfathered` label and re-run the `commits` job, which then
passes with a notice. The label exempts the whole pull request, commits
pushed after the cut-over included, to keep the rule simple. The job reads
the label when it runs, and ignores it on a pull request opened after the
cut-over.

Release Please's own commits pass this check too: its configuration sets
their header (`release` is a listed scope; its default, `chore(main): ...`,
is not) and signs them off as the App that writes them.

The job also checks the pull request's title, which follows the header's
rules because it becomes the merge commit's body, and must be as strong as the
strongest commit ([What Release Please reads](#what-release-please-reads)).
No pull request is exempt, not even a grandfathered one: retitling needs no
rebase, and an old-style title would leave the whole pull request out of the
changelog. Grandfathered commits with no type are left out of the comparison.

## Tool catalog

Each command has its own deep specification under `docs/specs/<tool-name>/`. All of
them resolve `CommonOptions` first and follow the
[architecture skeleton](#architecture-and-data-flow) above; the per-tool specs
focus on tool-specific config schema, reconciliation logic, reporting, and edge
cases, and link back to the shared sections here.

| Command | Spec | Category | Writes to |
| --- | --- | --- | --- |
| `pk-cron-runner` | [spec](../pk-cron-runner/spec.md) | Scheduler | Local locks/logs; Slack |
| `pk-sync-ps-to-ggroup` | [spec](../pk-sync-ps-to-ggroup/spec.md) | Sync | Google Group membership |
| `pk-sync-ps-to-cc` | [spec](../pk-sync-ps-to-cc/spec.md) | Sync | Constant Contact lists |
| `pk-create-ps-ministry-rosters` | [spec](../pk-create-ps-ministry-rosters/spec.md) | Sync/report | Google Drive spreadsheet files |
| `pk-validate-gcalendar-reservations` | [spec](../pk-validate-gcalendar-reservations/spec.md) | Audit | Google Calendar RSVPs |
| `pk-query-ps-memfam` | [spec](../pk-query-ps-memfam/spec.md) | Lookup (read-only) | — |
| `pk-print-ps-ministries` | [spec](../pk-print-ps-ministries/spec.md) | Lookup (read-only) | — |
| `pk-parishsoft-api-watch` | [spec](../parishsoft-api-watch/spec.md) | Audit (read-only) | Its own snapshots in the cache directory; Slack |
| `pk-stewardship` | [specs](../stewardship/spec.md) | Stewardship portal | Its own database and media; gated ParishSoft PUT |

## Recreating ParishKit from these specs

A reasonable build order to reconstruct the system:

1. **Foundation**: `config`, `files`, `retry`, `logging`, then `cli`
   (`CommonOptions`, common flags, precedence, write gate, error funnel,
   entry-point stubs). Establish `pyproject.toml` (entry points, extras
   `google`/`slack`/`dev`, ruff/pytest config) and `install.py`/runtime tree.
2. **Service clients**: `parishsoft` (+ `parishsoft_runtime`) per the
   [data layer](#parishsoft-data-layer) and
   [`parishsoft-api-analysis.md`](../../parishsoft-api-analysis.md); then
   `google.*`, `constant_contact`, `email.*`.
3. **Tools**: implement each `pk_<tool>.py` from its spec under
   `docs/specs/<tool-name>/`, plus its wrapper, `example-config.yaml`, and operator
   README. Read-only lookup tools first (`pk-query-ps-memfam`,
   `pk-print-ps-ministries`) are the simplest end-to-end exercise of the stack;
   the sync tools are the most involved.
4. **Operations**: `pk-cron-runner`, smoke tests, CI workflows, and
   release automation (`release-please.yml`, `release.yml`).
5. **Throughout**: maintain parish-neutrality, dry-run discipline, mocked
   credential-free tests, and the development guidelines above.
