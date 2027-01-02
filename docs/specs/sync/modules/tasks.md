# ParishKit Sync — Module framework tasks

Implementation tasks for the [modules spec](spec.md), tracked in
[#2216](https://github.com/epiphany40223/parishkit/issues/2216) (phases 1 to
4) and [#2217](https://github.com/epiphany40223/parishkit/issues/2217)
(phase 5), under epic
[#2205](https://github.com/epiphany40223/parishkit/issues/2205). The pages
follow the [Sync UI spec](../ui/spec.md) (collection table, configuration
form, common states) and the
[ParishKit UI conventions](../../ui-conventions/spec.md).

Phases 1 to 4 landed as five pull requests: one per phase, with phase 2
split in two (2a and 2b). Each task of phase 5 is a pull request; the last
one closes #2217.

Status marks: `[ ]` pending, `[x]` done, `[!]` blocked, `[~]` partial,
`[-]` skipped.

## Layout

New code lives in `src/parishkit/sync/modules/`, a Django app labelled
`sync_modules`, and its tests in `tests/sync/`. Sync never imports
`parishkit.stewardship`, and no module code lands here: a fake module under
`tests/sync/fake_module/` exercises every field kind with made-up data.

| Path | Holds |
|---|---|
| `modules/manifest.py` | `Manifest` and `Job`, checked when a module registers |
| `modules/registry.py` | The installed modules (`get(name)`, `all()`), from the `SYNC_MODULES` setting |
| `modules/schema.py` | Reading a config model into a field tree, plain-language errors, and diffs |
| `modules/references.py` | The reference types, and how one is named and known to be missing |
| `modules/names.py` | The current-names table: what it keeps, renames, and what is missing (5.1) |
| `modules/missing.py` | The words for what is missing and the rules that use it, and the message to the administrators (5.4) |
| `modules/lookups.py` | Lookups: their threads and limits, and what a page is told (5.2) |
| `modules/bounded.py` | The connection of a service's reader: its own addresses only, and a limit on its time and on an answer's size (5.2) |
| `modules/google_calendar.py` | Reads the names of calendars; loaded by the first lookup (5.2) |
| `modules/parishsoft.py` | Reads the names of ministries and workgroups, which no page uses yet (5.6), and of the organizations that a key opens, for Settings |
| `modules/runs.py` | Where the pages meet the job runner (#2214) |
| `modules/models.py` | `ModuleState`, `ConfigRevision`, `StateEntry` and `EntityName` |
| `modules/storage.py` | Current config, save, record and bulk changes, revert, Undo, and the state store |
| `modules/upgrades.py` | Startup config upgrades and their failure handling |
| `modules/urls.py`, `modules/views.py`, `modules/forms.py`, `modules/templates/sync/modules/`, `core/static/sync/components/config-form.*` | The generated pages (from phase 2) |

## Decisions this plan makes

Each is added to the spec in the pull request that implements it.

- **Revisions are per module.** One JSON document per module, as the spec
  says, so a bulk action across many rules is one revision.
  - Revision numbers count up per module.
  - The module's History tab lists every revision. A record's History tab
    lists the revisions that changed that record, with module-wide
    numbers, so the numbers there have gaps.
  - Reverting from a record's page restores only that record. Reverting
    from the module's History restores the whole document.
- **Records have identities.** Every record in a collection (a list of
  records, such as rules) has a framework-assigned `id` that never
  changes, so a record can be found across revisions, edits and
  reordering. A record model may add an `enabled` field, which the
  collection table's Turn on and Turn off act on.
- **Stale checks are per record.** A record's Save, Revert and Delete are
  refused as out of date only when that record changed since the page
  loaded, so two administrators can edit different rules at once. The
  refusal names who saved last and when (UI-R-004).
- **Modules register through a setting.** The `SYNC_MODULES` setting lists
  the dotted paths of manifests: built-in modules in `settings/base.py`, and
  the fake module in `settings/test.py`.
- **Startup upgrades run in `parishkit-sync serve`**, before gunicorn
  starts.
  - With the maintenance barrier up (an update in progress), a failure
    fails `/health` (HTTP 503) and names the module, so the updater rolls
    back.
  - Without it, the module is disabled, and the failure is audited and
    sent through `notify.send`.
- **Per-job schedules and per-job enabling belong to
  [#2214](https://github.com/epiphany40223/parishkit/issues/2214).** It owns
  the scheduler and the module's Schedule tab. This issue stores whether the
  module as a whole is enabled.

## Tasks

- [x] **1** Manifest, registry, storage, revisions and upgrades: the back end (`pr/sync-modules-core`, Refs #2216)
  - [x] **1.1** `modules/manifest.py`: a frozen `Manifest` holding:
    - `name` (a slug), `title`, `version` and `description`;
    - `config_model` (a Pydantic model);
    - `config_version` (at least 1) and `upgrades`, one function per older version, each taking a document and returning the next version's;
    - `jobs`, each a `Job(name, title, schedule, timeout, stall_timeout)`;
    - `consumes` and `produces` (dataset names, stored for #2214).

    Registration refuses, with a message naming the module: a missing or extra upgrade step; duplicate job names; a config model whose defaults don't validate; a collection whose record model has no `id`.
    _Spec: spec.md#manifest_
  - [x] **1.2** `modules/registry.py`: loads `SYNC_MODULES` once. `get(name)` raises `UnknownModule`. A Django system check reports a bad manifest at startup.
    _Spec: spec.md#manifest_
  - [x] **1.3** `modules/schema.py`: reads a config model into a field tree that the renderer and diffs share, with these kinds:
    - text, integer and decimal;
    - On/Off (bool) and a choice (`Literal` or `Enum`);
    - a list of scalars;
    - a nested model (a group);
    - a collection (a list of records with `id`);
    - a discriminated union (`Field(discriminator="type")`);
    - a reference (a typed hook; see 4.1).

    Each field has a title, help text and a widget hint (`json_schema_extra={"widget": …}`). An unsupported annotation fails registration, naming the field: a gap in the renderer is fixed there, never worked around. Pydantic's errors become plain-language messages keyed by field path ("Enter a whole number", "Choose one of …"), never Pydantic's own wording.
    _Spec: spec.md#config-schema_
  - [x] **1.4** `modules/models.py`, in its own migration:
    - `ModuleState` (module, enabled, upgrade failure);
    - `ConfigRevision` (module, number, who, when, `config_version`, the full document, the kind (save, revert, bulk, Undo or upgrade) and a one-line summary), with (module, number) unique;
    - `StateEntry` (module, key, JSON value), the key-value state store.

    A module without a revision starts from its model's defaults, saved as revision 1 by the system on first read.
    _Spec: spec.md#storage_
  - [x] **1.5** `modules/storage.py`, with every write in one transaction:
    - `current(name)`, returning the revision and the typed config;
    - `save(name, document, *, actor, base)` for the module-level fields;
    - for records: `save_record` and `add_record` (a new `id`; a duplicate copies a record under a new `id`), `delete_records`, and `set_enabled(ids, on)`, each bulk change being one revision;
    - `undo(revision)`, which restores the records a bulk change touched, as a new revision;
    - `revert(name, number, *, actor, record=None)`;
    - `diff(a, b)`, giving the changed fields by titled path with the old and new values;
    - `state.get` and `state.set`.

    Every write validates against the current schema and is refused, naming the reason:
    - as out of date when its base is stale (who saved last, and when);
    - during the maintenance barrier;
    - when a revision can't be upgraded or validated.

    Saves, reverts and Undo are audited (`audit.record`, with no document contents), and enabling or disabling the module is audited too.
    _Spec: spec.md#saving-preview-and-revisions_
  - [x] **1.6** `modules/upgrades.py`: `upgrade_all()` runs each module's upgrades in memory from its stored `config_version`, validates the result, and saves it as one system revision, or saves nothing. Failures follow the startup-upgrade decision above. `serve` calls it, and `/health` reports `config_upgrades: ok | failed` (HTTP 503 while one failed during maintenance).
    _Spec: spec.md#config-upgrades, ../deployment/spec.md#updater_
  - [x] **1.7** The fake module (`tests/sync/fake_module/`): `config_version` 3, with upgrades from 1 and 2, and every field kind from 1.3, including a collection of records with `enabled` and a union. Tests cover registration refusals, every storage path, the stale and maintenance refusals, upgrades (success, failure inside and outside an update, never a partial upgrade), revert from an old `config_version`, an unrevertable revision, diffs, and audit records without document contents.
    _Spec: spec.md_
  - [x] **1.8** Spec: add the decisions above to [spec.md](spec.md) (revisions, record identities, stale checks, registration, startup upgrades) and to the [Sync UI spec's back-end behaviour](../ui/spec.md#back-end-behaviour-the-designs-assume) list.
    _Spec: spec.md_

- [x] **2a** Generated pages: the Modules list, forms and History (`pr/sync-modules-pages`, Refs #2216)
  - [x] **2.1** The Modules list and each module's page: every registered module with its enabled state, and an On/Off switch that saves in place (UI-R-010, UI-R-016), refused during maintenance with its reason (UI-R-013) and, when the module's config upgrade still fails, with that reason. The sidebar's Modules section lists the registered modules. Until 2.4, the module page lists each collection's records as plain links to their pages, with Add.
    _Spec: ../core/spec.md#pages, ../ui/spec.md#syncs-layer_
  - [x] **2.2** The configuration form (`config-form.html`): text, numbers, On/Off, choices, lists of scalars and nested groups, rendered from the field tree with titles and help, for the module-level settings and for a record (its page, Add, and Duplicate, which copies a record under a new `id` with the fields its module marks `unique` left empty). A union field is a read-only summary, "not editable yet" until 3.1, and a save keeps its stored value. Save is unavailable with "No changes to save" until something changes. It saves in place, as #2445's Settings sections do, carrying the part's revision token:
    - 200 with the region and the status words;
    - 400 with field marks, an error summary and the submitted values (UI-R-015), with errors that clear on edit;
    - 409 out of date, naming who saved last and when;
    - 503 during maintenance.

    The leave guard uses a dialog for links inside Sync and the browser's own prompt otherwise. Preview this change is unavailable with its reason, from one include that 4.3 replaces.
    _Spec: ../ui/spec.md#configuration-form_
  - [x] **2.3** The History tab, for the module and for a record: the revision table (25, 50, 100 or All rows, kept in the address), Compare showing the changed fields only, and Revert in a dialog that stays open while its request is out, explains a refusal on its status line, and warns before discarding unsaved edits. A record's History says that revision numbers are shared by the whole module. [Damaged config](spec.md#damaged-config) is shown as text with no inputs, under a notice naming the damage and its repair (Revert, or Reset to defaults behind a confirmation); every write but those is refused through one storage guard, and turning the module on waits for the repair. Revert, Reset and On each take their availability from the same storage check that refuses them.
    _Spec: ../ui/spec.md#configuration-form, spec.md#damaged-config_
  - [x] **2.5a** Browser and axe tests (`tests/sync/browser/test_modules_browser.py`) for every state of 2.1 to 2.3 against the fake module, including two sessions editing the same settings (out of date).
    _Spec: ../ui/spec.md#common-states_

- [x] **2b** Generated pages: collection tables (`pr/sync-modules-table`, Refs #2216)
  - [x] **2.4** The collection table (`table.html`, UI-R-030 to UI-R-032), replacing 2.1's plain record list:
    - search;
    - the Show filter (All, Off), kept in the address (`?status=off`);
    - sortable headings and paging (25, 50, 100 or All);
    - selection of the current page only, with 24 px targets, where a row that leaves the view is unticked;
    - the bulk bar (Turn on, Turn off, Delete) under one write lock, each one revision with Undo, its reserved line holding the reason or the result;
    - row Edit, Duplicate (2.2's record page, copied from the row) and Delete (in a confirm dialog);
    - Add.

    The Broken filter and notice came with references (4.1).
    _Spec: ../ui/spec.md#collection-table, spec.md#generated-ui_
  - [x] **2.5b** Browser and axe tests (`tests/sync/browser/test_modules_table_browser.py`) for every state of 2.4, including two sessions editing one record (out of date) and different records (both saved).
    _Spec: ../ui/spec.md#common-states_

- [x] **3** Discriminated unions: variant pickers (`pr/sync-modules-unions`, Refs #2216)
  - [x] **3.1** A union field renders a Type select that shows only the chosen variant's fields (UI-R-014: hidden fields are not sent or validated). Changing the type keeps another variant's typed values until Save, and the summary says which fields the save drops. Lists of union records (sources) support add and remove, with numbered titles.
    _Spec: spec.md#config-schema, ../ui/spec.md#configuration-form_
  - [x] **3.2** Diffs and History name the variant ("Source 1 (Ministry)"), and a revert across a variant change validates as a whole. Browser and axe tests.
    _Spec: spec.md#saving-preview-and-revisions_

- [x] **4** Typed hooks for later issues (`pr/sync-modules-hooks`, Closes #2216)

  The [job runner's plan](../jobs/tasks.md) needs three more things from 4.3:
  - `Job.run`, the dotted path of the job's function. Registration checks its form only; the child alone imports it, so the web process never loads a module's client libraries.
  - Each dataset has exactly one producing module, with exactly one job, and the graph has no cycle.
  - Timeouts are whole seconds from 1 to 86,400, and the stall timeout is not above the total.

  - [x] **4.1** References ([#2217](https://github.com/epiphany40223/parishkit/issues/2217)): a `Reference` annotation (its kind; a list of them holds several) that stores durable IDs only. A reference without a picker shows what is stored, and its Change button is unavailable with the reason (`references.PICKERS`). Saving with a missing reference is allowed (the UI spec's back-end list). `references.names(uses)` and `references.broken(uses)` came with 5.1, the picker for one entity with 5.3 and the one for several with 5.5.
    _Spec: spec.md#references_
  - [x] **4.2** Credential slots ([#2213](https://github.com/epiphany40223/parishkit/issues/2213)): `Manifest.credentials` maps slot names to `parishkit.sync.secrets.slots.Slot`, checked at registration, and `slots.declared()` reads it. `Manifest.core_credentials` names the slots of Sync's own that its jobs use too, as the ParishSoft download does. The module page's Credentials section shows `slots.status()` and links to `slots.binding_url()`. Config never holds a secret or a binding. The module name `core` is reserved ([#2213](https://github.com/epiphany40223/parishkit/issues/2213): the core owns the `core/parishsoft` slot), so a manifest named `core` is refused at registration.
    _Spec: ../credential-store/spec.md#slots-and-binding_
  - [x] **4.3** Jobs, datasets and Preview ([#2214](https://github.com/epiphany40223/parishkit/issues/2214)): the registry checks that every consumed dataset has a producer. #2214 has since replaced what stood in for Preview this change, Run now and the Schedule tab. What a Preview is asked with is in the [jobs spec](../jobs/spec.md#preview-runs) and its [task 9.1](../jobs/tasks.md). A run reads its config through `storage.current()`, which refuses [damaged config](spec.md#damaged-config) with a plain reason (`storage.Damaged`); the runner records that as a failed run with that reason.
    _Spec: ../jobs/spec.md#preview-runs_
  - [x] **4.4** Close out: every hook has a test pinning its placeholder (`tests/sync/test_modules_hooks.py`, "Placeholders"), which the issue that owns it changes with the code. Neither issue is done by replacing one place: 4.1 and 4.3 say what each must change. `fake_module/planned.py` declares modules shaped like the real ones (the ParishSoft download, Google Groups, rosters, calendars and Constant Contact), to check that the hooks fit them.
    _Spec: spec.md_

- [ ] **5** References, pickers and current names (each task a pull request, Refs #2217)

  The calendar module ([#2223](https://github.com/epiphany40223/parishkit/issues/2223)) needs 5.1 to 5.4 and nothing from ParishSoft. Other lookups come with the first module that uses each: groups with [#2220](https://github.com/epiphany40223/parishkit/issues/2220), lists with [#2221](https://github.com/epiphany40223/parishkit/issues/2221), and Drive files, whose search runs at Google as the person types, with [#2222](https://github.com/epiphany40223/parishkit/issues/2222). Editing a list of groups (#2222's role sheets) is a pull request of its own just before #2222. Tests never ask a real service.

  - [x] **5.1** Names (`pr/sync-names`): `modules/names.py` and its table. `storage.new_revision` registers what a revision references; `names.saw(kind, found, asked=…, complete=…, gone=…)` stores what a service answered, never over a newer answer, and logs renames and what goes missing or is found again. `references.names()` and `references.broken()` read it, so the Broken filter and notice work as soon as a service has answered. Nothing calls `saw` yet.
    _Spec: spec.md#current-names-table, spec.md#missing-references_
  - [x] **5.2** Lookups (`pr/sync-lookups`), calendars first, with Check now on the collection table, which asks about all that the module's config references:
    - A manifest entry maps each kind of reference to the slot its lookup uses; ParishSoft's kinds use Sync's own. Registration refuses a reference whose kind has none.
    - A lookup runs in a thread of the portal, not in a process, for want of memory on the smallest server. The spec's rule that the portal never loads a client library gets this one exception, with its reason and what the thread may do: one bounded read of names and IDs, never a write.
    - A thread can't be killed. So after 30 seconds the lookup is over for the person whatever the thread does; a late answer is dropped; a hung thread doesn't block the next lookup; and their number has a small limit, past which the page says so.
    - The client libraries are imported when the first lookup needs them, not at start.
    - A credential of a module that is off may be used, as a module is set up before it is turned on: through a function of its own in the [credential store](../credential-store/spec.md#slots-and-binding), which needs a signed-in administrator and serves nothing but lookups.
    - A timer ends the lookup's connections when its time is over, however slowly the service sends.
    - What the service gave no clear answer about is stored as such (`unsure`), and the page says so.
    - No list or credential reaches the disk or a log, nor do a client library's messages about them.
    - A lookup calls `names.saw`, never with a complete list. It asks for each referenced calendar that the list lacks by itself, and sends those that the service says it doesn't have as `gone`.
    - Where a service can't be asked, the page says why, for example that its credential is missing, with a link to where that is fixed.
    _Spec: spec.md#lookups, ../ui/spec.md#collection-table_
  - [x] **5.3** The picker for one entity (`pr/sync-picker`), calendars first, and the form reading a reference, inside unions and added items too. The record's own page marks a missing entry wherever it stands, a union's fields included. Browser and axe tests.
    - A picker's lookup keeps the list's entries, and an ID that was typed, in memory for 5 minutes, which Check now doesn't need. Neither they nor the filter's text reach the disk or a log.
    - A save takes the names of newly chosen entities from the signed proof that each entry of the list carries, not from the list in memory, which may be gone by then. Each has the time at which the service was asked.
    - Calendars are those on the account's own list, and one may be added by its ID, which must be looked up before it can be saved.
    _Spec: spec.md#pickers, ../ui/spec.md#entity-picker_
  - [x] **5.4** A missing reference fails its rule (after the jobs' [task 4](../jobs/tasks.md)):
    - `jobs/missing.py` holds `MissingReference`, and `reported`, a block that a job runs in: making the error is noted for the whole process, so a job that catches it and goes on still ends as failed, naming the rule and the ID. A job's threads are covered too.
    - The worker runs each job in `reported`. `ctx.looking_up` turns a service's "no such ID" into the same error and stores it. Jobs reach `names.saw` only through `ctx.saw`, which does nothing in a Preview. A download sends the time at which it asked.
    - A test (`tests/sync/references_gone.py`) goes through every installed module and each of its reference fields, takes the entity away, and checks that the rule changes nothing, the others run and the step fails. Each module adds its `World` there.
    - One message when an entity is missing and in use (`missing.tell`; decided by the Administrator, 2027-01-01), remembered in `EntityName.told_at`. [#2468](https://github.com/epiphany40223/parishkit/issues/2468), which makes `notify.send` send, must see that it also works in a job's own process, or hands the message to the portal. Its message for a failed run must leave out one that failed only for what the administrators were told is missing: each such entity has a `told_at`. A failure for one without it makes the usual message.
    - **For [#2219](https://github.com/epiphany40223/parishkit/issues/2219):** its function that rebuilds the ParishSoft data must raise `MissingReference` for an unknown ID, as the [Module API](../jobs/spec.md#something-that-is-missing) says. Its download passes every ministry and workgroup, as a complete list, to `ctx.saw`, once it has checked the organization. It fails on an empty or cut-short answer and publishes nothing then.
    _Spec: spec.md#missing-references, ../jobs/spec.md#something-that-is-missing_
  - [x] **5.5** The picker for several (`pr/sync-picker-several`): chips, Select all shown, missing and renamed entries (*Proposed:* a rename's note shows for 30 days), and lists of hundreds. The record's own page marks every missing entry, a union's fields included, as the table names only five ("and 5 more"), also in a list whose kind has no picker yet. Browser and axe tests.
    - The IDs go in one hidden input, one per line, and the proofs in another, so a list of 2,000 stays far below the limits of one request.
    - The tests have a made-up module with lists (`fake_module.planned.TEAMS`), as no kind but calendars can be listed until 5.6.
    _Spec: spec.md#pickers, ../ui/spec.md#entity-picker_
  - [x] **5.6** ParishSoft lookups: ministries, member and family workgroups, each after the check of the organization that #2219's setting names.
    - The reader is there (`modules/parishsoft.py`), and takes the organization's number as an argument. It uses the shared ParishSoft client without its cache, its retries and its rereads, which would sleep past the lookup's time.
    - The setting is there: `CoreSettings.parishsoft_organization_id`, which Settings' ParishSoft section fills (`core/settings_sections/parishsoft.py`).
    - `lookups.READERS` and `LISTERS` make Check now and the picker work for these kinds. Without a confirmed organization both are unavailable, with a link to Settings. These kinds have no search by ID (the Administrator, 2027-01-02).
    _Spec: spec.md#lookups, spec.md#references_

- [x] **6** Modules that need one another (`pr/sync-turn-both-on`, Refs #2220): `modules/needs.py` and the question on the switch, for every module that consumes a dataset.
  _Spec: spec.md#modules-that-need-one-another, ../ui/spec.md#turning-a-module-on-or-off_
