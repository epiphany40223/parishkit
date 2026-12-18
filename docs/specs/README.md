# ParishKit specifications

Design and behavior specifications for ParishKit, written so the system could be
re-created from them. They cross-reference each other; shared material lives in
one place and is linked rather than duplicated. Each specification file is named
`spec.md`.

- **[intro/spec.md](intro/spec.md)** — top-level system spec: design intent,
  goals, architecture, the shared "common code" philosophy, configuration/runtime
  model, testing/CI philosophy, versioning, and development guidelines. Start
  here.

- **[stewardship/spec.md](stewardship/spec.md)** — web application for annual
  parish census, Ministry stewardship, and financial stewardship campaigns.
  Its cross-linked subsystem specs cover architecture, data/reconciliation,
  both portals, background work, reports, deployment, and operations.
  Its [UI spec](stewardship/ui/spec.md) covers the look, shells and
  exceptions of pages on the new base templates. Its
  [UX conventions](stewardship/ui-conventions/spec.md) govern classic pages
  until each is converted
  ([#2420](https://github.com/epiphany40223/parishkit/issues/2420)), then
  only the rules that stay Stewardship's own, and take precedence over
  Stewardship's feature specs.

- **[ui-conventions/spec.md](ui-conventions/spec.md)** — ParishKit UI
  conventions: the general UI rules (each with an ID such as `UI-R-010`),
  the shared visual foundation and the product layer contract for Sync,
  every new ParishKit web product and every Stewardship page on a new base
  template. Its
  [precedence section](ui-conventions/spec.md#scope-and-precedence) says
  which spec governs which Stewardship page.

- **[security/spec.md](security/spec.md)** — ParishKit security
  conventions: the product-neutral security rules (each with an ID such as
  `SEC-R-001`) that every product's specs link to rather than restate.

- **[process-safety/spec.md](process-safety/spec.md)** — ParishKit process
  safety: the product-neutral rules (each with an ID such as `PS-R-006`)
  for starting, limiting, signalling and reaping programs, and for tests
  that reach a kill. Product specs link to these rules rather than restate
  them.

- **[host-tooling/spec.md](host-tooling/spec.md)** — ParishKit host
  tooling: the one installer and one updater every product installed on
  a VM shares (rule IDs such as `HT-R-001`): supported platforms,
  delivery, release verification, host state, the update policy, logging,
  and each product's module. A draft under review
  ([#3216](https://github.com/epiphany40223/parishkit/issues/3216)).

- **[automation/spec.md](automation/spec.md)** — ParishKit admin
  automation: the product-neutral rules (each with an ID such as
  `AUTO-R-001`) for reaching a product's admin pages from a command line
  through one generic `pages`/`get`/`post`/`help` interface over the
  product's real views, with no per-page command-line twins. Host-level
  tools (installers, updaters, operator scripts) are outside it.

- **[sync/spec.md](sync/spec.md)** — ParishKit Sync, the small web portal
  that runs the periodic integrations (ParishSoft to Google Groups and
  Constant Contact, ministry rosters, calendar reservation checks) as
  modules and replaces the per-tool commands below as each module reaches
  parity. Its subsystem specs cover the core app, credentials, jobs,
  modules and configuration, providers, logging and deployment, and its
  [UI spec](sync/ui/spec.md) covers Sync's look, shell and components.

- **[statements/spec.md](statements/spec.md)** — ParishKit Statements, the
  offline desktop app for Windows and macOS that splits ParishSoft's
  end-of-year contribution statement PDF into a PDF per family and makes a
  copy of it for double-sided printing: its behaviour, processes,
  departures from the repository's conventions, packaging and release.

The related ParishSoft API comparison lives one level up in the docs root:
**[../parishsoft-api-analysis.md](../parishsoft-api-analysis.md)** (v1 vs. v2,
which API ParishKit uses, the write-capability analysis, and the switch/hybrid
recommendation).

Per-tool specifications (one folder per command in `scripts/`):

- **[pk-cron-runner/spec.md](pk-cron-runner/spec.md)** — scheduler/runner.
- **[pk-sync-ps-to-ggroup/spec.md](pk-sync-ps-to-ggroup/spec.md)** — Google Group
  membership sync.
- **[pk-sync-ps-to-cc/spec.md](pk-sync-ps-to-cc/spec.md)** — Constant Contact list
  sync.
- **[pk-create-ps-ministry-rosters/spec.md](pk-create-ps-ministry-rosters/spec.md)** —
  ministry rosters into Google Drive/Sheets.
- **[pk-validate-gcalendar-reservations/spec.md](pk-validate-gcalendar-reservations/spec.md)** —
  Google Calendar reservation auditor.
- **[pk-query-ps-memfam/spec.md](pk-query-ps-memfam/spec.md)** — member/family
  lookup.
- **[pk-print-ps-ministries/spec.md](pk-print-ps-ministries/spec.md)** —
  ministry-name listing.
- **[parishsoft-api-watch/spec.md](parishsoft-api-watch/spec.md)** —
  `pk-parishsoft-api-watch`, which reports changes to ParishSOFT's
  published API documents and release notes.

The `scripts/smoke-tests/` helpers are intentionally not given a per-tool spec;
the smoke-test philosophy is part of the
[intro spec's testing section](intro/spec.md#testing-ci-and-quality-philosophy).
