# ParishKit Sync — Specification

ParishKit Sync is a small web portal that runs ParishKit's periodic
integrations: ParishSoft to Google Groups, ParishSoft to Constant Contact,
ministry roster spreadsheets, and Google Calendar reservation checks. It
replaces the command-line tools specified under `docs/specs/pk-*/`. Once each
module reaches parity with its tool, that tool is deleted; there is no
command-line backward compatibility.

This file is the overview. Subsystem specs hold the detail and link to each
other rather than repeating it:

| Spec | Covers |
|---|---|
| [core](core/spec.md) | Django app, sign-in, administrators, first-run setup, settings |
| [credentials](credential-store/spec.md) | Encrypted credential store, master key, OAuth refresh |
| [jobs](jobs/spec.md) | Scheduler, dataset graph, child processes, progress, job control |
| [modules](modules/spec.md) | Module manifest, config schema, generated config UI, durable references |
| [providers](providers/spec.md) | Identity, file upload, mail and notification interfaces |
| [logging](logging/spec.md) | Structured log, audit trail, search, export, retention |
| [deployment](deployment/spec.md) | Image, release, installer, updater, verification, disk budget |
| [host tooling](host-tooling/spec.md) | How the installer, host command, end-to-end test and updater are written, delivered and tested; their safety requirements |

Module specs: [ParishSoft download](parishsoft-download/spec.md),
[Google Groups](google-groups/spec.md),
[Constant Contact](constant-contact/spec.md),
[ministry rosters](ministry-rosters/spec.md) and
[calendar reservations](calendar-reservations/spec.md).

General UI rules come from the
[ParishKit UI conventions](../ui-conventions/spec.md), which Sync follows
by rule ID. Sync's own look, shell and components are in the
[Sync UI spec](ui/spec.md); page-specific UX lives in the subsystem specs.

Tracking: epic [#2205](https://github.com/epiphany40223/parishkit/issues/2205)
and its sub-issues.

## Goals

1. **Unattended, periodic and loud on failure**, like the command-line tools
   it replaces (see the [system spec](../intro/spec.md#design-intent-and-goals)).
2. **Small.** One parish per VM. A 1 GB VM is the comfortable target; a
   512 MB VM is supported (see [Footprint](#footprint)).
3. **Configured in a web UI**, not YAML. Modules declare what they need; the
   core renders the UI, stores the config and keeps the history.
4. **Holds no upstream data** between runs (see
   [No cached upstream data](#no-cached-upstream-data)).
5. **Modular.** Sign-in, uploads, mail and notifications are provider
   interfaces with pluggable back-ends; functionality comes from
   self-contained modules that declare their dependencies.
6. **Secure updates.** It updates itself by default, and every image is
   verified before it runs.
7. **Resilient to renames.** Config binds durable upstream IDs, not names.

## Product boundaries

- **Name and identifiers.** Product name *ParishKit Sync*; Python package
  `parishkit.sync`; image `ghcr.io/epiphany40223/parishkit-sync`; release tags
  `sync-vX.Y.Z`. Stewardship's tags become `stewardship-vX.Y.Z` in
  [#2203](https://github.com/epiphany40223/parishkit/issues/2203).
- **Separate from Stewardship.** Sync and Stewardship are separate portals,
  each with its own image and release. Neither imports the other. Code that
  both use lives in `src/parishkit/` outside `sync/` and `stewardship/`, and
  an import-boundary test enforces this (see [CI and release](#ci-and-release)).
  The Stewardship image leaves out `src/parishkit/sync/`
  ([#2208](https://github.com/epiphany40223/parishkit/issues/2208)); the
  shared `parishkit` wheel still contains both. Sync's image
  ([#2209](https://github.com/epiphany40223/parishkit/issues/2209)) needs its
  own Dockerfile-specific ignore file, since the repository-root one builds
  no Sync source.
- **Reads ParishSoft only.** Sync reads ParishSoft and never creates a
  ParishSoft write session: its code names none of ParishSoft's write entry
  points, whose only caller is Stewardship's publication worker.
  `tests/test_import_boundary.py` enforces this.
- **No mass move.** Shared modules stay where they are today. New Sync code
  goes in `src/parishkit/sync/` and its tests in `tests/sync/`.
- **One parish per VM.** One ParishSoft organization per installation.
- **All modules in one VM.** Every module runs in the same container on the
  same VM. VM size only changes how many module runs may run *at the same
  time* (see [jobs](jobs/spec.md#concurrency)).

## Architecture

```text
              Browser (administrators)
                       │  HTTPS (parish DNS name)
                       ▼
       Caddy container: TLS, automatic certificates
                       │  HTTP on a private Podman network
┌──────────────────────┼─────────────────────────────────┐
│ Sync container       ▼                                  │
│  gunicorn (1 worker) — Django web app ─── SQLite (WAL)  │
│        │                                  config,       │
│        │ scheduler thread                 credentials,  │
│        ▼                                  logs, audit   │
│  child process per module run ──► per-run tmpfs         │
│  (ParishSoft, Google, Constant Contact)   datasets      │
└─────────────────────────────────────────────────────────┘
        ▲ verified by digest
 Host: Podman + systemd, host-side updater, master-key keyring
```

- One Sync container, run by Podman under systemd. Podman is the only
  supported runtime.
- A Caddy container in front terminates HTTPS (see
  [deployment](deployment/spec.md#https)).
- Django and SQLite. No PostgreSQL, Celery or Valkey.
- The web process hosts the scheduler; each module run is a child process
  (see [jobs](jobs/spec.md)).
- The updater runs on the host, not in the container (see
  [deployment](deployment/spec.md#updater)).

## No cached upstream data

Sync keeps only configuration, encrypted credentials, administrator records,
logs, audit records and small per-module state. It does not keep ParishSoft,
Google or Constant Contact data between runs:

- A run's datasets (for example the ParishSoft download) live in a per-run
  temporary directory that is deleted when the run ends (see
  [jobs](jobs/spec.md#datasets)).
- Lookup results for config pickers are held in memory for 5 minutes at most,
  never on disk.
- **Exception: the current-names table.** For each entity that the config,
  or a revision kept in its history (*Proposed*), references, Sync stores the
  entity's latest name so the UI can show it. Sync never reads members'
  names or contact data for it, but a thing's own name, second line or ID may
  name a person, as a personal calendar's ID, an email address, does. It is
  kept, with the previous name and the dates, for as long as the history
  references the entity (see
  [modules](modules/spec.md#current-names-table)).
- Logs can contain parishioner names and email addresses; retention and
  redaction bound them (see [logging](logging/spec.md#retention)).

## Footprint

Measured on 2026-10-25 on a 512 MB DigitalOcean droplet (1 vCPU, 458 MB
usable, stock Ubuntu 24.04, Podman 4.9.3, no swap) with a production-sized
parish (about 1,300 families and 2,900 members)
([#2211](https://github.com/epiphany40223/parishkit/issues/2211)):

| Measurement | MB |
|---|---|
| Host "used" after boot settled, before Podman | 174 |
| Podman installed, idle (no daemon) | +2 |
| Child: Python / + ParishSoft client / + Google client libraries | 12 / 31 / 50 |
| Child after the full ParishSoft load (about 77 s, network-bound) | 106 |
| Child peak while serializing the dataset | 137 |
| Serialized ParishSoft dataset | 7.4 |
| Child after releasing the data (not returned to the OS) | 103 |
| Stock Django + gunicorn (1 worker) + SQLite, after 20 requests | 77 |
| **Web plus one child: host used peak** | **341 (116 available)** |

Consequences:

- A 512 MB VM runs one module child at a time. The real portal should add
  about 20–40 MB over stock Django, which still fits.
- A 1 GB VM can run two or three children at once.
- Children are required: released memory stays in the process, so module
  work must not run in the long-lived web process. The exceptions are the
  short [lookup](modules/spec.md#lookups) of names that a page asks for, and
  the [test message](providers/spec.md#mail) of Settings.
- Datasets are small; write them in a streaming format rather than one large
  in-memory serialization (which cost a 30 MB spike).
- The installer disables `multipathd` (27 MB, useless on a single-disk VM)
  and adds a 1 GB swapfile as a safety net only.

Measured again on 2027-01-02 with Sync's own image, portal, scheduler and
steps (arm64, container limited to 340 MB), as they were just before
[#4580](https://github.com/epiphany40223/parishkit/pull/4580) was merged
(da8862f2ae), with
[`tools/sync-memory`](../../../tools/sync-memory/measure.sh). The jobs were made
up: a download that writes a dataset of 7.4 MB, and jobs that read it, with the
number of people of the parish above.

| What ran, while pages were opened | Container at most, MB |
|---|---|
| No job | 101 |
| One job | 173 |
| Two jobs at once | 248 |
| Three jobs at once | 329 |
| One job that takes too much | ended at the limit, 340 |

- Each step took at most 98 MB. What its process shares with the portal's
  counts only once, so each adds about 75 MB to the container.
- The container's use was read once a second, so a short peak may be higher.
- The job that took too much was ended by the server, alone. The portal went on
  answering, and the step says "It was stopped by the server, perhaps because
  memory ran out."
- With the 176 MB that the droplet's own system took, one job leaves about
  110 MB of its 458 MB. So one at a time fits a 512 MB server, and two don't.
- This was a container and not a server, and amd64 may differ a little. To be
  confirmed on a real 512 MB server with the real download
  ([#2219](https://github.com/epiphany40223/parishkit/issues/2219)).

## Language and stack

Python, matching the rest of ParishKit. The host-side tools (installer,
host command, updater) are Python too, using only the standard library of
the host's own Python (see [host tooling](host-tooling/spec.md#runtime)).
Go helpers only where a concrete need appears.

## CI and release

- **Per-product CI.** A classifier (`tools/ci/affected.py`) maps changed
  paths to products (stewardship, sync, shared, infrastructure) and runs only
  the job groups a change can affect. It wraps
  `parishkit.stewardship.quality_paths`, so Stewardship's decisions stay
  identical; a Sync-only change runs only lint and Sync's `sync-tests`,
  `sync-process`, `sync-podman`, `sync-browser-engine`, `sync-browser` and
  `sync-image` jobs (the browser
  jobs run Sync's browser and axe checks in Chromium, Firefox and WebKit,
  each engine in shards,
  [#2458](https://github.com/epiphany40223/parishkit/issues/2458),
  [#2490](https://github.com/epiphany40223/parishkit/issues/2490),
  [#2531](https://github.com/epiphany40223/parishkit/issues/2531); the
  image job builds and smoke-tests Sync's image,
  [#2209](https://github.com/epiphany40223/parishkit/issues/2209)).
  Within Sync, each job runs only for what it reads
  ([#2665](https://github.com/epiphany40223/parishkit/issues/2665)):
  documentation no Sync test reads runs no Sync job, and the browser and
  image jobs run only for what Sync's UI, its browser tests or its image
  can see, not for host tooling or tests-only changes.
  On a pull request the browser jobs test Chromium alone, unless the label
  `ci: all-engines` asks for every engine; the nightly run and Sync's
  release evidence always test all three (the Administrator, 2026-12-16,
  [#3334](https://github.com/epiphany40223/parishkit/issues/3334); the guide's
  [browser engines](../../guides/stewardship-test-efficiency.md#syncs-browser-engines-on-pull-requests)).
  Sync owns the classifier
  ([#2207](https://github.com/epiphany40223/parishkit/issues/2207));
  the [test efficiency guide](../../guides/stewardship-test-efficiency.md#products-stewardship-and-sync)
  describes its rules.
- **Merge gate.** One aggregate job, `sync`
  ([#2814](https://github.com/epiphany40223/parishkit/issues/2814)), fails
  when any of `sync-tests`, `sync-process`, `sync-browser` and `sync-image`
  failed, was cancelled or did not run, and passes their skip only when the
  classifier skipped them on purpose, as Stewardship's gates do for theirs
  (the guide's
  [protected gates](../../guides/stewardship-test-efficiency.md#protected-gates)).
  It always reports on a pull request, so Sync failures can block merges
  (the Administrator, 2026-12-07) without blocking Stewardship-only pull
  requests, and Sync's release evidence requires it.
- **Import boundary.** A test (`tests/test_import_boundary.py`) fails if
  `parishkit.sync` imports `parishkit.stewardship` or the reverse, or if
  shared code imports either; the same holds for the two products' test
  trees.
- **Per-product test settings.** `tests/sync` does not run under Stewardship's
  Django settings. It runs in its own pytest process:
  `python -m pytest tests --ds parishkit.sync.settings.test`. Plain
  `python -m pytest` runs Stewardship's and the shared tests.
- **Release evidence.** A release of product P at commit T is satisfied by a
  full run at a main commit C in which P's own and the shared jobs ran and
  passed (others may have failed, but never in a cancelled or timed-out
  run), when every path in C..T is docs-safe or another product's own and
  cannot affect P's jobs.
  Only a product's own roots can ever be ignored: shared code, tooling,
  deployment, workflows, requirements, wrapper scripts and root files always
  break the match, and the release then runs a full run at T. When another
  product's own paths differ, the release re-checks the tagged tree: ruff
  and the import-boundary test, which refuse the release when they fail,
  and that product's fast tests, which only warn.
  `main-tree-evidence` applies the same rule per product, and a release
  train still needs every product's jobs green. The details are in the
  guide's [release evidence](../../guides/stewardship-test-efficiency.md#release-evidence)
  rules.
  Stewardship owns this change
  ([#2208](https://github.com/epiphany40223/parishkit/issues/2208)), building
  on [#2203](https://github.com/epiphany40223/parishkit/issues/2203).
- **Sync releases** are described in
  [deployment](deployment/spec.md#release-and-image).
- **Priority.** Stewardship comes first. Sync work that uses CI or touches
  shared code is scheduled in low-impact windows agreed with the Stewardship
  work.

## Retiring the command-line tools

When a module reaches parity with its tool (as defined by that tool's spec),
the same PR that completes the module deletes the tool's entry point,
`scripts/pk-*` wrapper and CLI-only tests. Shared logic and its tests stay in
shared code or move to `tests/sync`. After the last module, `pk-cron-runner`,
the CLI-only shared helpers and the CLI specs are retired, and the project
conventions in `CLAUDE.md` (scripts/ wrappers, YAML config, the
`/opt/parishkit` layout) are updated
([#2227](https://github.com/epiphany40223/parishkit/issues/2227)).
Stewardship's uses of shared helpers must keep working.

The two lookup tools, `pk-query-ps-memfam` and `pk-print-ps-ministries`, are
dropped with no Sync equivalent; the ministry picker covers browsing
ministry names.

## Legacy configuration import

A one-time back-end command imports existing YAML configs; it is not an
administrator UI feature (see [modules](modules/spec.md#legacy-yaml-import)).

## Rejected approaches

- **Rust or Go rewrite.** Memory is dominated by the OS, the container
  runtime and the data, not the language. A rewrite would discard tested
  integration code, and Rust lacks official Google and Microsoft Graph SDKs.
- **Reusing Stewardship's runtime** (PostgreSQL, Valkey, Celery, many
  services): suited to Stewardship's data and threat model, far too heavy for
  a stateless 512 MB VM.
- **Running modules in the web process.** Python rarely returns memory to the
  OS, threads cannot be killed safely, and one bad module could take down the
  UI. Only [lookups](modules/spec.md#lookups) do, within narrow limits, and
  the [test message](providers/spec.md#mail) of Settings.
- **Wrapping the CLI tools with fork/exec.** No CLI compatibility is needed,
  and module functions make dataset sharing natural.
- **Moving shared code into `src/parishkit/common/`.** It would conflict with
  in-flight Stewardship work and risk stored dotted paths, for little gain.
- **Separate VMs per module.** Unnecessary; one VM runs every module.

## Glossary

- **Module** — a self-contained unit of functionality with a manifest.
- **Job** — one schedulable entry point of a module; a module may have
  several.
- **Run** — one scheduler tick or manual trigger; contains steps.
- **Step** — one job execution inside a run, as one child process.
- **Dataset** — named data a step produces for other steps in the same run.
- **Reference** — a config value that points at an upstream entity by its
  durable ID.
- **Preview** — a dry run that shows planned changes without writing.
